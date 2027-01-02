"""The static fan page: credits, no third-party code, and a demo file in the live shapes."""

import json
import re
from pathlib import Path

from generator import demo_page

WEB = Path(__file__).resolve().parents[2] / "web"


def test_page_credits_statsbomb_and_says_it_is_not_official():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert "StatsBomb open data" in html
    assert "not affiliated with the Bundesliga" in html


def test_no_third_party_scripts_styles_or_logos():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    sources = re.findall(r'(?:src|href)="([^"]+)"', html)
    local = [s for s in sources if not s.startswith("https://github.com/")]
    assert all("://" not in s for s in local), local
    assert not list(WEB.glob("*.png")) and not list(WEB.glob("*.svg"))  # no club logos


def test_page_subscribes_with_the_appsync_events_protocol():
    js = (WEB / "app.js").read_text(encoding="utf-8")
    assert '"aws-appsync-event-ws"' in js
    assert "/event/realtime" in js
    assert "/api/matches/" in js
    assert "innerHTML" not in js  # names come from data: textContent only


def test_demo_file_is_current_and_in_the_live_shape():
    committed = json.loads((WEB / "demo.json").read_text(encoding="utf-8"))
    assert committed == json.loads(json.dumps(demo_page.build_demo(), ensure_ascii=False))
    commentary = [u for u in committed["updates"] if u["type"] == "commentary"]
    assert len(commentary) == 3  # one per goal, marked as sample text
    assert all(c["text"].startswith("Sample text, not written by a model") for c in commentary)
    updates = [u for u in committed["updates"] if u["type"] == "update"]
    final = updates[-1]["state"]
    assert (final["home"]["goals"], final["away"]["goals"]) == (3, 0)
    assert final["status"] == "Full time"
    sent = {e["eventId"] for u in updates for e in u["events"]}
    assert len(sent) == final["keyEvents"]


def test_commentary_is_shown_as_text_and_labelled_as_ai():
    script = (WEB / "app.js").read_text(encoding="utf-8")
    assert 'update.type === "commentary"' in script
    assert "AI commentary" in script
    assert "innerHTML" not in script
