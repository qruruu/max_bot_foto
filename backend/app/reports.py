from io import BytesIO
from textwrap import wrap
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import Date, cast, func, select
from sqlalchemy.orm import Session

from app.catalog import NON_WORK_STATUSES, Status, work_type_label
from app.chat_access import chat_condition
from app.config import settings
from app.contract_territories import contract_condition
from app.day_verification import confirmed_condition, last_confirmation_value
from app.models import District, Photo, User
from app.organization_context import workspace_url
from app.permissions import Permission, has_permission
from app.photo_ordering import photo_order, photo_position
from app.photo_scope import active_cohort_condition
from app.schemas import PhotoFilters
from app.work_types import work_catalog


def filtered(filters: PhotoFilters, user=None):
    stmt = select(Photo).where(Photo.preview_removed_at.is_(None), chat_condition(user), active_cohort_condition())
    if filters.review_day:
        # Day closure always uses the date on the photograph, even with receipt sorting.
        stmt = stmt.where(Photo.photo_date == filters.review_day)
    if filters.day_review:
        confirmed = confirmed_condition()
        stmt = stmt.where(confirmed if filters.day_review == "confirmed" else ~confirmed)
    if filters.day_ai_only:
        stmt = stmt.where(Photo.work_type_source == "AI")
    # Spam is an explicit archive view; normal lists, work reports and exports omit it.
    if filters.status != Status.SPAM:
        stmt = stmt.where(Photo.is_spam.is_(False))
    # An explicit status still opens the separate duplicate/forwarded/spam archive.
    if filters.work_only and filters.status not in NON_WORK_STATUSES:
        stmt = stmt.where(Photo.status.not_in(NON_WORK_STATUSES))
    received_date = cast(func.timezone(settings().app_timezone, Photo.received_at), Date)
    date_field = Photo.photo_date if filters.review_day else (
        func.coalesce(Photo.photo_date, received_date) if filters.date_basis == "photo" else received_date
    )
    if filters.day:
        stmt = stmt.where(date_field == filters.day)
    if filters.date_from:
        stmt = stmt.where(date_field >= filters.date_from)
    if filters.date_to:
        stmt = stmt.where(date_field <= filters.date_to)
    if filters.chat_id is not None:
        stmt = stmt.where(Photo.max_chat_id == filters.chat_id)
    if filters.contract_id:
        if not user or user.role != "ADMIN_OPERATOR":
            raise HTTPException(403, "Фильтр по контрактам доступен администратору организации")
        stmt = stmt.where(contract_condition(filters.contract_id))
    if filters.district_id is not None:
        stmt = stmt.where(
            Photo.district_id == filters.district_id if filters.district_id else Photo.district_id.is_(None)
        )
    if filters.work_type:
        stmt = stmt.where(
            Photo.work_type == filters.work_type if filters.work_type != "NONE" else Photo.work_type.is_(None)
        )
    if filters.accepted_only:
        stmt = stmt.where(Photo.status.in_([Status.ACCEPTED, Status.NEEDS_REVIEW]))
    if filters.status:
        stmt = stmt.where(Photo.status == filters.status)
    if filters.operator_id is not None:
        stmt = stmt.where(
            Photo.reviewed_by == filters.operator_id if filters.operator_id else Photo.reviewed_by.is_(None)
        )
    if filters.sender_id is not None:
        stmt = stmt.where(
            Photo.sender_id == filters.sender_id if filters.sender_id else Photo.sender_id.is_(None)
        )
    if filters.is_defect is not None:
        stmt = stmt.where(Photo.is_defect.is_(filters.is_defect))
    return stmt


def photo_list_position(db, filters: PhotoFilters, total: int, anchor: Photo | None, user=None):
    last_page = max(1, (total + filters.page_size - 1) // filters.page_size)
    if anchor is None or not total:
        return min(filters.page, last_page), None
    # Resolve the current row against the same order and filters as the archive.
    # If an edit removed it from the selection, return to its nearest remaining row.
    preceding = db.scalar(
        select(func.count()).select_from(filtered(filters, user).with_only_columns(Photo.id).where(
            photo_position(filters, anchor, before=True)
        ).subquery())
    )
    index = min(preceding, total - 1)
    return index // filters.page_size + 1, index % filters.page_size


def summarize(db: Session, filters: PhotoFilters, user=None):
    catalog = work_catalog(db)
    # Keep auxiliary archive counters, but never treat those events as work photos.
    # Even an old work_only=false link or an explicit archive status cannot add
    # duplicates/forwarded photos to district, chat or work-type breakdowns.
    selection = filtered(filters.model_copy(update={"work_only": False}), user)
    counts = dict(db.execute(
        selection.with_only_columns(Photo.status, func.count()).group_by(Photo.status)
    ).all())
    source = selection.where(Photo.status.not_in(NON_WORK_STATUSES)).subquery()
    chats = [
        {"id": str(cid), "name": name, "count": n}
        for cid, name, n in db.execute(
            select(source.c.max_chat_id, func.max(source.c.chat_name), func.count())
            .group_by(source.c.max_chat_id)
            .order_by(func.count().desc())
        )
    ]
    districts = [
        {"id": did or 0, "name": name or "Не определён", "count": n}
        for did, name, n in db.execute(
            select(source.c.district_id, District.name, func.count())
            .outerjoin(District, District.id == source.c.district_id)
            .group_by(source.c.district_id, District.name)
            .order_by(func.count().desc())
        )
    ]
    works = [
        {
            "id": code or "NONE",
            "name": work_type_label(code, catalog=catalog) or "Не определён",
            "count": n,
        }
        for code, n in db.execute(
            select(source.c.work_type, func.count())
            .group_by(source.c.work_type)
            .order_by(func.count().desc())
        )
    ]
    matrix = [
        {"chat_id": str(cid), "district_id": did or 0, "count": n}
        for cid, did, n in db.execute(
            select(source.c.max_chat_id, source.c.district_id, func.count()).group_by(
                source.c.max_chat_id, source.c.district_id
            )
        )
    ]
    work_district_matrix = [
        {"work_type": code or "NONE", "district_id": did or 0, "count": n}
        for code, did, n in db.execute(
            select(source.c.work_type, source.c.district_id, func.count())
            .group_by(source.c.work_type, source.c.district_id)
        )
    ]
    return {
        "total": sum(count for status, count in counts.items() if status not in NON_WORK_STATUSES),
        "accepted": counts.get(Status.ACCEPTED, 0) + counts.get(Status.NEEDS_REVIEW, 0),
        "counts": {s: counts.get(s, 0) for s in Status},
        "chats": chats,
        "districts": districts,
        "work_types": works,
        "matrix": matrix,
        "work_district_matrix": work_district_matrix,
        "day_updates": closed_day_updates(db, filters, user)
        if user is not None and has_permission(user, Permission.DAYS_REVIEW) else [],
    }


def closed_day_updates(db, filters, user):
    # Additions must remain visible even in an overview of confirmed photos.
    # These notifications follow the date ON the photo, including late receipts.
    additions = filtered(filters.model_copy(update={
        "day_review": None, "day_ai_only": False, "status": None,
        "accepted_only": False, "work_only": True, "date_basis": "photo",
    }), user).where(~confirmed_condition()).add_columns(
        last_confirmation_value().label("closed_at")
    ).subquery()
    rows = db.execute(
        select(additions.c.photo_date, func.count(),
               func.count().filter(additions.c.received_at > additions.c.closed_at),
               func.count().filter(additions.c.status == Status.NEEDS_REVIEW))
        .where(additions.c.closed_at.is_not(None))
        .group_by(additions.c.photo_date).order_by(additions.c.photo_date.desc())
    ).all()
    return [{"day": day, "pending": pending, "late": late, "needs_review": needs_review}
            for day, pending, late, needs_review in rows]


def photo_operator_name(photo: Photo, operators: dict[int, str]) -> str | None:
    if photo.reviewed_by is not None:
        return operators.get(photo.reviewed_by)
    if photo.work_type_source == "AI" and photo.work_type is not None:
        return "Нейросеть"
    return None


def photo_dict(photo: Photo, districts: dict[int, str], operators: dict[int, str], detail=False, catalog=None):
    excluded = {"attachment"}
    if not detail:
        excluded |= {"ocr_raw_text", "ocr_date_raw", "ocr_coordinates_raw", "ocr_address_raw", "ai_result"}
    result = {
        col.name: getattr(photo, col.name) for col in Photo.__table__.columns if col.name not in excluded
    }
    result.update(
        # MAX IDs can exceed JavaScript's safe integer range.
        max_chat_id=str(photo.max_chat_id),
        sender_id=str(photo.sender_id) if photo.sender_id is not None else None,
        sender_name=None,
        district_name=districts.get(photo.district_id),
        operator_name=photo_operator_name(photo, operators),
        work_type_name="Спам"
        if photo.is_spam
        else work_type_label(photo.work_type, photo.is_defect, catalog),
        preview_url=workspace_url(f"/api/photos/{photo.id}/preview") if photo.sha256 else None,
    )
    return result


def literal(value):
    # Excel formula injection is prevented for every string, including chat/filename/OCR text.
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def export_period_label(filters: PhotoFilters) -> str:
    start = max(filter(None, (filters.day, filters.review_day, filters.date_from)), default=None)
    end = min(filter(None, (filters.day, filters.review_day, filters.date_to)), default=None)
    if start and end:
        if start > end:
            return "Период отчёта: даты фильтров не пересекаются"
        period = f"{start:%d.%m.%Y}" if start == end else f"{start:%d.%m.%Y} — {end:%d.%m.%Y}"
    elif start:
        period = f"с {start:%d.%m.%Y}"
    elif end:
        period = f"по {end:%d.%m.%Y}"
    else:
        period = "за всё время"
    return f"Период отчёта: {period}"


PHOTO_EXPORT_WIDTHS = (10, 18, 18, 24, 23, 19, 20, 13, 13, 25, 16, 15, 17, 21, 26, 34, 41, 24)
PHOTO_EXPORT_FORMATS = {2: 'dd"."mm"."yyyy', 3: "hh:mm:ss", 4: 'dd"."mm"."yyyy hh:mm:ss', 13: "0.00%"}


def write_excel_sheet(workbook, name, columns, rows, period_label):
    ws = workbook.create_sheet(name)
    detail = name == "Все фото"
    matrix = len(columns) > 2 and not detail
    if detail:
        widths = PHOTO_EXPORT_WIDTHS
    elif matrix:
        widths = (27, *(max(16, min(24, len(label) + 5)) for label in columns[1:-1]), 14)
    else:
        widths = (33, 18)

    ws.freeze_panes = "A3"
    ws.sheet_view.showGridLines = False
    ws.sheet_format.defaultRowHeight = 16
    ws.row_dimensions[1].height = 26
    ws.row_dimensions[2].height = 29 if detail or matrix else 22
    for index, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(index)].width = width

    last_title_column = min(len(columns), 4)
    ws.merged_cells.add(f"A1:{get_column_letter(last_title_column)}1")
    period = WriteOnlyCell(ws, value=period_label)
    period.font = Font(size=14, bold=True, color="123C37")
    period.fill = PatternFill("solid", fgColor="E5F3EF")
    period.alignment = Alignment(vertical="center", indent=1)
    ws.append([period])

    header_font = Font(size=10, bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="164E47")
    header_alignment = Alignment(vertical="center", wrap_text=True, indent=1)
    headers = []
    for label in columns:
        cell = WriteOnlyCell(ws, value=literal(label))
        cell.font, cell.fill, cell.alignment = header_font, header_fill, header_alignment
        headers.append(cell)
    ws.append(headers)

    body_font = Font(size=10, color="21312F")
    total_font = Font(size=10, bold=True, color="164E47")
    stripe = PatternFill("solid", fgColor="F2F7F6")
    white = PatternFill("solid", fgColor="FFFFFF")
    total_fill = PatternFill("solid", fgColor="E5F3EF")
    text_alignment = Alignment(vertical="center", wrap_text=not detail, indent=1)
    number_alignment = Alignment(vertical="center", horizontal="right", indent=1)
    last_row = 2
    for last_row, row in enumerate(rows, 3):
        fill = white if last_row % 2 else stripe
        lines = 1
        cells = []
        for index, value in enumerate(row, 1):
            cell = WriteOnlyCell(ws, value=literal(value))
            total = matrix and index == len(columns)
            cell.font, cell.fill = (total_font, total_fill) if total else (body_font, fill)
            if isinstance(value, str):
                if not detail:
                    lines = max(lines, len(wrap(value, width=max(8, widths[index - 1] - 4))))
                cell.alignment = text_alignment
            elif detail and index in (2, 3, 4):
                cell.alignment = text_alignment
            else:
                cell.alignment = number_alignment
            if detail and index in PHOTO_EXPORT_FORMATS:
                cell.number_format = PHOTO_EXPORT_FORMATS[index]
            cells.append(cell)
        if lines > 1:
            ws.row_dimensions[last_row].height = min(409, 6 + lines * 14)
        ws.append(cells)
    ws.auto_filter.ref = f"A2:{get_column_letter(len(columns))}{last_row}"


def export_excel(db: Session, filters: PhotoFilters, user=None) -> bytes:
    # Normal exports follow the work report. An explicit auxiliary status can
    # still export that separate archive through filtered()'s status exception.
    filters = filters.model_copy(update={"work_only": True})
    catalog = work_catalog(db)
    wb = Workbook(write_only=True)
    period_label = export_period_label(filters)

    def sheet(name, columns, rows):
        write_excel_sheet(wb, name, columns, rows, period_label)

    districts = dict(db.execute(select(District.id, District.name)).all())
    operators = dict(db.execute(select(User.id, User.name)).all())

    def photo_rows():
        for p in db.scalars(filtered(filters, user).order_by(*photo_order(filters)).execution_options(yield_per=500)):
            yield [
                p.id,
                p.photo_date,
                p.photo_time,
                p.received_at.astimezone(ZoneInfo(settings().app_timezone)).replace(tzinfo=None),
                p.chat_name,
                districts.get(p.district_id),
                "Спам" if p.is_spam else work_type_label(p.work_type, p.is_defect, catalog),
                p.latitude,
                p.longitude,
                p.detected_address,
                p.detected_city,
                p.status,
                p.ai_confidence,
                p.work_type_source,
                p.max_message_id,
                p.stored_filename,
                p.yandex_disk_path,
                photo_operator_name(p, operators),
            ]

    sheet(
        "Все фото",
        [
            "ID",
            "Дата фотографии",
            "Время фотографии",
            "Дата и время получения",
            "Чат",
            "Микрорайон",
            "Вид работы",
            "Latitude",
            "Longitude",
            "Адрес",
            "Город",
            "Статус",
            "AI confidence",
            "Источник классификации",
            "MAX message ID",
            "Имя файла",
            "Путь на Яндекс.Диске",
            "Оператор",
        ],
        photo_rows(),
    )
    report = summarize(db, filters, user)
    for key, title in [
        ("chats", "По чатам"),
        ("districts", "По микрорайонам"),
        ("work_types", "По видам работ"),
    ]:
        sheet(title, ["Название", "Количество"], ([x["name"], x["count"]] for x in report[key]))
    counts = {(x["chat_id"], x["district_id"]): x["count"] for x in report["matrix"]}
    sheet(
        "Чат × микрорайон",
        ["Чат"] + [d["name"] for d in report["districts"]] + ["Всего"],
        (
            [c["name"]] + [counts.get((c["id"], d["id"]), 0) for d in report["districts"]] + [c["count"]]
            for c in report["chats"]
        ),
    )
    work_counts = {(x["work_type"], x["district_id"]): x["count"] for x in report.get("work_district_matrix", [])}
    sheet(
        "Вид работы × микрорайон",
        ["Вид работы"] + [d["name"] for d in report["districts"]] + ["Всего"],
        ([w["name"]] + [work_counts.get((w["id"], d["id"]), 0) for d in report["districts"]] + [w["count"]]
         for w in report["work_types"]),
    )
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
