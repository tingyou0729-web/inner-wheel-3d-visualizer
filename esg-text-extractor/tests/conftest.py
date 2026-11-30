import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from esg_extract.config import DEFAULTS  # noqa: E402


@pytest.fixture()
def cfg():
    return copy.deepcopy(DEFAULTS)


@pytest.fixture(scope="session")
def fixture_pdfs(tmp_path_factory):
    from make_fixtures import make_all
    return make_all(tmp_path_factory.mktemp("pdfs"))


# ---------------------------------------------------------------- 假的 Anthropic client（不連網、不花錢）

def _fake_message(text_blocks, model="claude-sonnet-5-5", stop="end_turn", usage=(5000, 1200)):
    return SimpleNamespace(
        stop_reason=stop, stop_details=None, model=model,
        content=[SimpleNamespace(type="text", text=json.dumps({"blocks": text_blocks}, ensure_ascii=False))],
        usage=SimpleNamespace(input_tokens=usage[0], output_tokens=usage[1],
                              cache_creation_input_tokens=0, cache_read_input_tokens=0))


class FakeBatches:
    def __init__(self, parent):
        self.parent = parent
        self.created = {}

    def create(self, requests):
        requests = list(requests)
        for r in requests:
            self.parent.check_params(r["params"])
        bid = f"msgbatch_{len(self.created) + 1:04d}"
        self.created[bid] = requests
        return SimpleNamespace(id=bid, processing_status="in_progress")

    def retrieve(self, bid):
        return SimpleNamespace(id=bid, processing_status="ended")

    def results(self, bid):
        for r in self.created[bid]:
            cid = r["custom_id"]
            if self.parent.fail_ids and cid in self.parent.fail_ids:
                yield SimpleNamespace(custom_id=cid, result=SimpleNamespace(
                    type="errored", error=SimpleNamespace(error=SimpleNamespace(message="overloaded"))))
                continue
            yield SimpleNamespace(custom_id=cid, result=SimpleNamespace(
                type="succeeded", message=_fake_message(self.parent.blocks_for(cid), r["params"]["model"])))


class FakeMessages:
    def __init__(self, parent):
        self.parent = parent
        self.batches = FakeBatches(parent)
        self.calls = []

    def create(self, **params):
        params.pop("betas", None)
        params.pop("fallbacks", None)
        self.parent.check_params(params)
        self.calls.append(params)
        return _fake_message(self.parent.blocks_for("sync"), params["model"])


class FakeClient:
    def __init__(self, fail_ids=None):
        self.messages = FakeMessages(self)
        self.beta = SimpleNamespace(messages=self.messages)
        self.fail_ids = set(fail_ids or [])

    @staticmethod
    def blocks_for(cid):
        return [{"type": "header_footer", "text": "範例公司 2023 永續報告書"},
                {"type": "paragraph", "text": "掃描頁內容：本頁為影像，需要光學字元辨識才能取得文字。"}]

    @staticmethod
    def check_params(p):
        assert p["output_config"]["format"]["type"] == "json_schema"
        img = p["messages"][0]["content"][0]
        assert img["type"] == "image" and img["source"]["media_type"] == "image/jpeg"
        if p["model"] == "claude-sonnet-5-5":
            assert p["thinking"] == {"type": "between_tools"}
        if p["model"] == "claude-haiku-5-5":
            assert p["thinking"] == {"type": "disabled"}
        assert "temperature" not in p


@pytest.fixture()
def fake_client():
    return FakeClient()
