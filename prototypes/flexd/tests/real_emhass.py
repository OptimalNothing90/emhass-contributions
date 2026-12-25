"""EMHASS's own code in this process, for tests that have to know what it makes of a
request. Needs `pip install emhass==0.21.0` (Python 3.10 to 3.12); without it these tests
are skipped and the compose smoke test stays the only one that meets the real thing."""

import asyncio
import logging
import pathlib
import tempfile
from datetime import datetime, timedelta

import pytest

emhass = pytest.importorskip("emhass")
import orjson  # noqa: E402
from emhass import command_line as cl  # noqa: E402
from emhass import utils  # noqa: E402

ROOT = pathlib.Path(emhass.__file__).parent
LOG = logging.getLogger("real_emhass")
CONF = {
    "set_use_pv": True,
    "set_use_battery": False,
    "maximum_power_from_grid": 17000,
    "number_of_deferrable_loads": 0,
    "num_threads": 1,
}


async def _no_home_assistant(self):
    self.ha_config = {"currency": "EUR"}
    return True


async def run(payload: dict, step_min: int, solve: bool = True, **conf):
    """(input data EMHASS works with, plan as a data frame or None)."""
    paths = {
        "root_path": ROOT,
        "defaults_path": ROOT / "data/config_defaults.json",
        "associations_path": ROOT / "data/associations.csv",
    }
    with pytest.MonkeyPatch.context() as patch, tempfile.TemporaryDirectory() as tmp:
        patch.setattr(cl.RetrieveHass, "get_ha_config", _no_home_assistant)
        cl.OptimizationCache.clear()
        paths["data_path"] = pathlib.Path(tmp)
        _, secrets = await utils.build_secrets(paths, LOG, no_response=True)
        config = await utils.build_config(paths, LOG, paths["defaults_path"])
        config |= CONF | {"optimization_time_step": step_min} | conf
        params = await utils.build_params(paths, secrets, config, LOG)
        data = await cl.set_input_data_dict(
            paths,
            "profit",
            orjson.dumps(params).decode(),
            orjson.dumps(payload).decode(),
            "naive-mpc-optim",
            LOG,
            get_data_from_file=False,
            dry_run=True,
        )
        assert data, "EMHASS refused the request"
        plan = await cl.naive_mpc_optim(data, LOG, debug=False) if solve else None
        return data, plan


class RealEmhass:
    """The driver's dry run with EMHASS behind it. The payload names every forecast, so
    EMHASS's own clock does not matter and the records can carry the test's."""

    def __init__(self, step_min: int, **conf):
        self.step, self.conf = timedelta(minutes=step_min), conf
        self.anchor: datetime | None = None
        self.payloads: list[dict] = []

    async def dry_run(self, payload: dict, *, timeout_s: float) -> list[dict]:
        from flexd.emhass_driver import NoSolution

        self.payloads.append(payload)
        minutes = self.step // timedelta(minutes=1)
        _, plan = await run(payload, minutes, **self.conf)
        status = str(plan["optim_status"].iloc[0])
        if "ptimal" not in status or "nfeasible" in status:
            raise NoSolution(f"EMHASS found no plan ({status})")
        records = orjson.loads(plan.to_json(orient="records", date_format="iso"))
        for i, rec in enumerate(records):
            rec["timestamp"] = (self.anchor + i * self.step).isoformat()
        return records


def run_sync(*args, **kw):
    return asyncio.run(run(*args, **kw))
