"""V-02/V-03: BFF vs legacy board on same seed; core no-regression."""
import pytest

from conftest import http

pytestmark = [pytest.mark.p0, pytest.mark.preview]


def test_legacy_board_serves_fixture_task(stack):
    status, _, body = http(stack["legacy"], "GET", "/")
    assert status == 200
    assert stack["seed"]["task_id"] in str(body) or \
        stack["seed"]["project"] in str(body)


def test_bff_and_legacy_agree_on_task_presence(stack, bff):
    tid = stack["seed"]["task_id"]
    _, _, legacy = http(stack["legacy"], "GET", "/")
    status, _, detail = bff("GET", f"/api/board/v1/tasks/{tid}")
    assert status == 200
    assert (tid in str(legacy)) == (tid in str(detail))
