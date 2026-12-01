"""Contract territories come from the organization's existing reporting settings."""
from sqlalchemy import Integer, select, text

from app.models import DailyReportingSettings, Photo


def contract_options(db):
    contracts = db.scalar(select(DailyReportingSettings.config["contracts"]).where(DailyReportingSettings.id == 1))
    return [{"id": contract["id"], "number": contract["number"]} for contract in contracts or []]


def contract_condition(contract_id):
    districts = text("""
        SELECT DISTINCT d.value::integer AS id
        FROM daily_reporting_settings s
        CROSS JOIN LATERAL jsonb_array_elements(s.config->'areas') a
        CROSS JOIN LATERAL jsonb_array_elements_text(a->'district_ids') d
        WHERE s.id = 1 AND a->>'contract_id' = :territory_contract_id
    """).bindparams(territory_contract_id=contract_id).columns(id=Integer)
    return Photo.district_id.in_(districts)
