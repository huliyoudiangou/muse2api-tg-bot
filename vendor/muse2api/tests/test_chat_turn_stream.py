"""Offline replay for multi-bubble, search-pause and draft-rewrite chat turns."""

import sys
import time as real_time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine import ChatSnapshotText, MuseEngine, MuseGenerationError  # noqa: E402


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def run_timed_turn(states, timeout=300):
    clock = FakeClock()
    engine = MuseEngine(SimpleNamespace(profile_dir=str(ROOT), chat_timeout=timeout))
    engine.page = SimpleNamespace(js=lambda _s: "")

    def poll():
        for start, end, state in states:
            if start <= clock.now < end:
                return state
        return states[-1][2]

    def sleep(sec):
        clock.sleep(sec)

    fake_time = SimpleNamespace(time=clock.time, sleep=sleep)
    orig_time = sys.modules["engine"].time
    sys.modules["engine"].time = fake_time
    engine._poll_chat_turn = poll
    engine._send = lambda _p: "clicked"
    try:
        chunks = list(engine._chat_stream_turn("帮我查一下", timeout, None))
    except MuseGenerationError as exc:
        return {"error": str(exc), "elapsed": round(clock.now, 2)}
    finally:
        sys.modules["engine"].time = orig_time
    out = ""
    replaced = False
    for ch in chunks:
        if isinstance(ch, ChatSnapshotText):
            out = str(ch)
            replaced = True
        else:
            out += ch
    return {"text": out, "replaced": replaced, "elapsed": round(clock.now, 2)}


# 1. Reddit search pause without stop button for 8s (old code stopped after 0.6s)
preface = "我来查一下今天 Reddit 上的热门话题。"
body = "以下是今天 Reddit 上的热门话题：\n\n1. 科技：AI 芯片与开源模型\n2. 游戏：新游发售\n3. 科学：太空探索进展"
r = run_timed_turn(
    [
        (0.0, 0.5, ([], False, False)),
        (0.5, 2.0, ([preface], True, False)),
        # Tool search gap: text frozen, stop button briefly gone, busy flag also missed.
        (2.0, 12.0, ([preface], False, False)),
        (12.0, 13.0, ([preface], True, True)),
        (13.0, 40.0, ([preface, body], False, False)),
    ],
    timeout=60,
)
assert "error" not in r, r
assert r["text"] == preface + "\n\n" + body, r
assert r["elapsed"] < 20.0, r
print("PASS: Reddit preface survives an 8s stop-less search gap and delivers results")

# 2. Browser page load slow (60s idle, no recognized spinner) -> still completes
final_r = "刚看了 Reddit 的 r/popular Hot 榜。\n\n• r/AskReddit：圣诞节话题讨论最热烈\n• 科技版：开源模型发布"
browser_card_label = "Browser\n已完成 · 查询 Reddit 热门话题\n打开预览"
r = run_timed_turn(
    [
        (0.0, 0.5, ([], False, False)),
        (0.5, 2.0, ([preface], True, False)),
        (2.0, 62.0, ([preface], False, False)),  # Browser loading, spinner selector missed
        # Even if Browser card text leaks into bubble list, it must be filtered out:
        (62.0, 63.0, ([preface, browser_card_label], True, False)),
        (63.0, 120.0, ([preface, browser_card_label, final_r], False, False)),
    ],
    timeout=150,
)
assert "error" not in r, r
assert r["text"] == preface + "\n\n" + final_r, r
assert "打开预览" not in r["text"] and "Browser" not in r["text"], r["text"]
print("PASS: 60s slow Browser tool phase survives and tool-card labels are filtered")

# 2c. Exact screenshot case: 'Browser\nWorking' bubble with no stop button and JS busy=False
preface_night = "我来查一下今晚 Reddit 上的热门话题。"
body_night = "刚看了 Reddit 的 r/popular Hot 榜。\n\n• r/AskReddit：圣诞节话题讨论\n• r/technology：AI 新模型"
r = run_timed_turn([
    (0.0, 0.5, ([], False, False)),
    (0.5, 2.0, ([preface_night], True, False)),
    (2.0, 62.0, ([preface_night, "Browser\nWorking"], False, False)),
    (62.0, 65.0, ([preface_night, "Browser\n已完成 · 查询 Reddit 热门话题\n打开预览"], False, False)),
    (65.0, 120.0, ([preface_night, "Browser\n已完成 · 查询 Reddit 热门话题\n打开预览", body_night], False, False)),
], timeout=150)
assert "error" not in r, r
assert r["text"] == preface_night + "\n\n" + body_night, r
assert "Working" not in r["text"] and "Browser" not in r["text"], r["text"]
assert r["elapsed"] > 65.0, r
print("PASS: 'Browser\\nWorking' bubble never emitted and never ends turn during 60s tool run")

# Tool card appears BEFORE any prose bubble (60s tool-first turn)
r = run_timed_turn([
    (0.0, 2.0, (["Browser\nWorking"], False, False)),
    (2.0, 55.0, (["Browser\nWorking"], False, False)),
    (55.0, 60.0, (["Browser\n已完成 · 查询\n打开预览"], True, False)),
    (60.0, 90.0, ([body_night], False, False)),
], timeout=120)
assert "error" not in r and r["text"] == body_night, r
print("PASS: tool-only start without preface text survives slow tool execution")

# 2d. Exact 22:27 screenshot: 'Browser\nSwitching...\nOpen browser' intermediate step
preface_227 = "我来查一下今晚 Reddit 的热门话题。"
body_228 = "今晚 22:28 刚查的 r/popular Hot，平安夜榜单以新闻争议和轻松帖混杂为主：\n\n• r/TikTokCringe：Walmart 员工误指顾客偷窃 — 约 1.2 万赞\n• r/Fauxmoi：前特朗普幕僚考虑竞选总统"
r = run_timed_turn([
    (0.0, 0.5, ([], False, False)),
    (0.5, 2.0, ([preface_227], True, False)),
    (2.0, 48.0, ([preface_227, "Browser\nWorking"], False, False)),
    (48.0, 80.0, ([preface_227, "Browser\nSwitching r/popular sorting to Hot\nOpen browser"], False, False)),
    (80.0, 82.0, ([preface_227, "Browser\n已完成 · 查询 Reddit 热门话题\n打开预览"], False, False)),
    # Gap after tool marked complete before final prose starts
    (82.0, 90.0, ([preface_227, "Browser\n已完成 · 查询 Reddit 热门话题\n打开预览"], False, False)),
    (90.0, 120.0, ([preface_227, "Browser\n已完成 · 查询 Reddit 热门话题\n打开预览", body_228], False, False)),
], timeout=180)
assert "error" not in r, r
assert r["text"] == preface_227 + "\n\n" + body_228, r
assert "Switching" not in r["text"] and "Open browser" not in r["text"], r["text"]
assert r["elapsed"] > 90.0, r
print("PASS: exact Switching/Open browser intermediate card waits for final Reddit answer")

# 2e. Exact 22:58 screenshot after link patch: whitespace collapsed 'BrowserWorking'
preface_gh = "我来查本周 GitHub 涨星最快的项目，并核对链接。"
body_gh = "按 GitHub 官方 Trending「This week」榜，前五名是：\n\n1. Ray-lea/Argus (https://github.com/Ray-lea/Argus) — 本周 +11,651 星"
for variant_work, variant_done in (
    ("BrowserWorking", "Browser已完成 · Find top GitHub projects"),
    ("Browser\nWorking", "Browser已完成 · Find top GitHub projects"),
    ("Browser Working", "Browser 已完成"),
):
    r = run_timed_turn([
        (0.0, 0.5, ([], False, False)),
        (0.5, 2.0, ([preface_gh], True, False)),
        (2.0, 40.0, ([preface_gh, variant_work], False, False)),
        (40.0, 42.0, ([preface_gh, variant_done], False, False)),
        (42.0, 90.0, ([preface_gh, variant_done, body_gh], False, False)),
    ], timeout=150)
    assert "error" not in r, (variant_work, r)
    assert r["text"] == preface_gh + "\n\n" + body_gh, (variant_work, r["text"])
    assert "Browser" not in r["text"], (variant_work, r["text"])
print("PASS: collapsed 'BrowserWorking' and non-spaced card labels never leak or end turn early")

# 2f. Exact 23:12 screenshot: '我正在查…查到就发你' + 28s post-tool silent thinking gap
preface_2312 = "我正在查 GitHub 本周 Trending，按“本周新增 Star 数”排序取前 5，查到就发你（含项目链接）。"
body_2312 = "按 GitHub 官方 Trending「This week」榜，前五名是：\n\n1. Ray-lea/Argus (https://github.com/Ray-lea/Argus) — 本周 +11,651 星"
assert MuseEngine._chat_text_is_preface(preface_2312), "preface_2312 must be recognised as waiting notice"
r = run_timed_turn([
    (0.0, 0.5, ([], False, False)),
    (0.5, 3.0, ([preface_2312], True, False)),
    (3.0, 50.0, ([preface_2312, "BrowserWorking"], False, False)),
    (50.0, 78.0, ([preface_2312, "Browser已完成 · Find top GitHub projects"], False, False)),
    (78.0, 95.0, ([preface_2312, body_2312], False, False)),
], timeout=180)
assert "error" not in r, r
assert r["text"] == preface_2312 + "\n\n" + body_2312, r
assert r["elapsed"] > 78.0, r
print("PASS: 28s post-tool thinking gap after '我正在查…查到就发你' survives and delivers results")

# 2b. Only preface forever -> never deliver preface as a fake final answer
r = run_timed_turn(
    [
        (0.0, 0.5, ([], False, False)),
        (0.5, 240.0, ([preface], False, False)),
    ],
    timeout=180,
)
assert "error" in r and "查询说明" in r["error"], r
assert r["elapsed"] >= 150.0, r
print("PASS: a lone preface never masquerades as a finished answer")

# 3. News bubble draft replaced/re-rendered -> no duplicated article
p = "我来查一下今天的新闻，顺便看看你之前的偏好。"
draft = "早上好，maki。今天是 12月24日平安夜。\n\n国际\n俄乌停火开始。\n\n科技\nSpaceX 回收成功。\n\n我个人觉得今天最值得盯的是\n\n深入讲 AI 芯片管制这条\n只看科技/AI 新闻\n只看财经市场"
final = "早上好，maki。今天是 12月24日平安夜。\n\n国际\n俄乌停火开始。\n\n科技\nSpaceX 回收成功。\n\n我个人觉得今天最值得盯的是 AI 芯片管制法案特朗普签不签。\n\n深入讲 AI 芯片管制这条\n只看科技/AI 新闻\n只看财经市场"
r = run_timed_turn(
    [
        (0.0, 0.5, ([], False, False)),
        (0.5, 2.0, ([p], True, False)),
        (2.0, 5.0, ([p, draft[:80]], True, False)),
        (5.0, 9.0, ([p, draft], True, False)),
        # Final bubble replaces/supersedes draft without preface:
        (9.0, 20.0, ([p, final], False, False)),
    ],
    timeout=60,
)
assert "error" not in r, r
assert r["text"] == p + "\n\n" + final, r["text"]
assert r["text"].count("早上好，maki") == 1, r["text"]
assert "AI 芯片管制法案特朗普签不签" in r["text"], r["text"]
print("PASS: rewritten news draft is replaced cleanly, article is not duplicated")

# 4. Same-bubble full rewrite from short opening text into full body
r = run_timed_turn(
    [
        (0.0, 0.5, ([], False, False)),
        (0.5, 3.0, ([preface], True, False)),
        (3.0, 20.0, ([body], False, False)),
    ],
    timeout=60,
)
assert r["text"] == body, r
print("PASS: bubble replacing preface with body yields clean body via snapshot")

# 5. Normal short chat still finishes promptly (~2.5s idle after stop button clears)
r = run_timed_turn(
    [
        (0.0, 0.3, ([], False, False)),
        (0.3, 1.0, (["你好，有什么可以帮你？"], True, False)),
        (1.0, 20.0, (["你好，有什么可以帮你？"], False, False)),
    ],
    timeout=30,
)
assert r["text"] == "你好，有什么可以帮你？" and r["elapsed"] < 6.0, r
print(f"PASS: normal chat completes promptly in {r['elapsed']}s simulated time")

# 6. Fresh thread for chat when previous bubbles exist
calls = []
fake_page = SimpleNamespace(
    send=lambda m, p=None: calls.append((m, p)),
    js=lambda script: "true" if "needs_nav" not in script else True,
)
# Directly check the JS condition embedded in reset_thread navigates for chat.
import inspect

src = inspect.getsource(MuseEngine.reset_thread)
assert (
    "if (forChat) {\n                    return (window.location.pathname !== '/thread/new') || bubbleCount > 0;" in src
)
print("PASS: chat threads do not reuse previous page history")
