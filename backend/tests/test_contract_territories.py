import pytest
from sqlalchemy import select

from app.contract_territories import contract_condition, contract_options
from app.models import DailyReportingSettings, Photo


@pytest.mark.integration
def test_filter_reads_all_groups_of_the_selected_contract(db):
    config = {"contracts": [{"id":"a","number":"60"},{"id":"b","number":"58"}],
              "areas": [{"contract_id":"a","district_ids":[1,2]},
                        {"contract_id":"a","district_ids":[3]},
                        {"contract_id":"b","district_ids":[4]}]}
    db.add(DailyReportingSettings(id=1, config=config))
    db.flush()
    assert contract_options(db) == config["contracts"]
    for key, expected in [("a",[1,2,3]), ("b",[4]), ("missing",[])]:
        selection = contract_condition(key).right
        assert sorted(db.scalars(selection.element)) == expected
        assert list(db.scalars(select(Photo.id).where(contract_condition(key)))) == []
