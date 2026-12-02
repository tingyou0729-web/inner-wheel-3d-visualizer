import copy
import sys
from pathlib import Path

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


# ---------------------------------------------------------------- 假的 Claude 呼叫（不登入、不消耗用量）

OK_BLOCKS = [{"type": "header_footer", "text": "範例公司 2023 永續報告書"},
             {"type": "paragraph", "text": "掃描頁內容：本頁為影像，需要光學字元辨識才能取得文字。"}]


class FakeCall:
    """模擬 call_subscription(model, jpeg, hint, cfg)。

    script：依序回傳的結果或要丟出的例外；用完後一律回傳成功。
    """

    def __init__(self, script=None):
        self.script = list(script or [])
        self.calls = []

    def __call__(self, model, jpeg, hint, cfg):
        assert jpeg[:2] == b"\xff\xd8"                     # 送出的是 JPEG
        self.calls.append((model, hint))
        if self.script:
            item = self.script.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return {"status": "ok", "blocks": OK_BLOCKS, "served_model": model,
                "usage": {"input_tokens": 5000, "output_tokens": 1200}, "api_equivalent_usd": 0.03}


@pytest.fixture()
def fake_call():
    return FakeCall()
