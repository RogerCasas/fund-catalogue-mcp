import pytest
from mcp import Client

from fund_catalogue_mcp.catalogue import Catalogue
from fund_catalogue_mcp.demo import write_demo
from fund_catalogue_mcp.server import build_server


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def catalogue(tmp_path):
    cat = Catalogue(write_demo(tmp_path / "demo.sqlite"))
    yield cat
    cat.close()


@pytest.fixture
async def client(catalogue):
    # In-memory: the real protocol code runs, without a process or network.
    async with Client(await build_server(lambda: catalogue, burst=1000)) as c:
        yield c
