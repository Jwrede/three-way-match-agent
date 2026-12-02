import pytest

from three_way_match import erp


@pytest.fixture(scope="module")
def erp_url():
    if not (erp.CAP_DIR / "node_modules" / "@sap" / "cds").exists():
        pytest.skip("CAP service not installed (npm ci in cap/)")
    with erp.running() as url:
        yield url
