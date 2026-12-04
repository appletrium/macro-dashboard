#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
최신 data/날짜.json 을 요약해 텔레그램으로 보냅니다.

실행:  python3 notify.py            (record.py 다음에 실행)
       python3 notify.py --dry-run  (보내지 않고 메시지만 출력)

필요한 것 (환경변수 또는 .env):
  TELEGRAM_BOT_TOKEN  — @BotFather 에서 만든 봇 토큰
  TELEGRAM_CHAT_ID    — 메시지를 받을 내 채팅 ID
둘 중 하나라도 없으면 아무것도 보내지 않고 정상 종료합니다(수집 작업을 막지 않음).
"""

import glob
import html
import json
import os
import sys
import time

import requests

from record import DATA_DIR, ENV_PATH, INDICATORS

PAGES_URL = "https://appletrium.github.io/macro-dashboard/"
GROUP_TITLES = {1: "📊 시장 심리", 2: "💰 주요 자산", 3: "🇺🇸 미국 매크로"}
RATE_UNITS = ("%", "%p")   # 금리류는 변화율 대신 bp 차이로 표시


def load_env(name):
    """환경변수 → .env 순서로 값을 읽습니다."""
    val = os.environ.get(name, "").strip()
    if val:
        return val
    if os.path.exists(ENV_PATH):
        with open(ENV_PATH, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith(name + "="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def load_recent(n=8):
    """최근 data 파일 n개를 최신순으로 돌려줍니다."""
    files = sorted(glob.glob(os.path.join(DATA_DIR, "*.json")))[-n:]
    return [json.load(open(p, encoding="utf-8")) for p in reversed(files)]


def prev_value(history, key):
    """직전 파일들 중 가장 최근의 정상(ok) 값 — 하루 수집 실패가 있어도 비교 가능."""
    for snap in history:
        ind = snap.get("indicators", {}).get(key) or {}
        if ind.get("status") == "ok" and ind.get("value") is not None:
            return ind["value"]
    return None


def fmt_value(v, unit):
    if unit in RATE_UNITS:
        return f"{v:.2f}{unit}"
    if unit == "B":
        return f"{v:,.0f}B" if abs(v) >= 100 else f"{v:,.2f}B"
    if abs(v) >= 1000:
        return f"{v:,.0f}"
    return f"{v:,.2f}"


def mark(delta, invert):
    """대시보드와 같은 색 규칙: 상승=🟢, 하락=🔴 (invert 지표는 반대), 변화 없음=⚪."""
    if delta is None or abs(delta) < 1e-9:
        return "⚪"
    up = delta > 0
    return "🔴" if up == bool(invert) else "🟢"


def line_for(ind, cur, pv):
    name = html.escape(ind["name"])
    if not cur or cur.get("status") != "ok" or cur.get("value") is None:
        return f"⚫ {name}: 수집 실패"
    v, unit = cur["value"], cur.get("unit") or ind.get("unit")
    if unit in RATE_UNITS:
        pct = cur.get("change_pct")
        if pct is not None:      # FRED 금리: 직전 발표 대비 변화율 → bp로 환산
            bp = round((v - v / (1 + pct / 100)) * 100)
        else:                    # 재무부 금리: 직전 저장 스냅샷과 비교
            bp = None if pv is None else round((v - pv) * 100)
        chg = "" if bp is None else f" ({bp:+d}bp)"
        period = cur.get("period")
        if bp is not None and period and period != "전일":
            chg = chg[:-1] + f" {period})"
        return f"{mark(bp, ind.get('invert'))} {name}: {fmt_value(v, unit)}{chg}"
    pct = cur.get("change_pct")
    chg = "" if pct is None else f" ({pct:+.2f}%)"
    period = cur.get("period")
    if pct is not None and period and period != "전일":
        chg = chg[:-1] + f" {period})"
    return f"{mark(pct, ind.get('invert'))} {name}: {fmt_value(v, unit)}{chg}"


def build_message(today, history):
    cur_ind = today["indicators"]
    out = [f"<b>📈 매크로 요약 · {today['date']}</b>"]

    for g, title in GROUP_TITLES.items():
        out.append("")
        out.append(f"<b>{title}</b>")
        for ind in INDICATORS:
            if ind["group"] == g:
                out.append(line_for(ind, cur_ind.get(ind["key"]), prev_value(history, ind["key"])))

    sectors = [(ind["name"], ind["category"], cur_ind.get(ind["key"], {}).get("change_pct"))
               for ind in INDICATORS if ind["group"] == 4]
    sectors = sorted([s for s in sectors if s[2] is not None], key=lambda s: s[2], reverse=True)
    if sectors:
        fmt = lambda s: f"{html.escape(s[0])} {s[2]:+.2f}%"
        out.append("")
        out.append("<b>🏭 섹터</b>")
        out.append("상위: " + ", ".join(fmt(s) for s in sectors[:3]))
        out.append("하위: " + ", ".join(fmt(s) for s in sectors[-3:][::-1]))

    out.append("")
    out.append(f'<a href="{PAGES_URL}">대시보드 열기</a>')
    return "\n".join(out)


def send_telegram(token, chat_id, text):
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
               "disable_web_page_preview": True}
    for attempt in range(3):
        try:
            r = requests.post(url, json=payload, timeout=15)
            if r.status_code == 429:   # 요청 과다 → 안내된 시간만큼 쉬고 재시도
                time.sleep(r.json().get("parameters", {}).get("retry_after", 5))
                continue
            r.raise_for_status()
            return True
        except requests.RequestException as e:
            print(f"  텔레그램 전송 실패({attempt + 1}/3): {e}")
            time.sleep(3)
    return False


def main():
    recent = load_recent()
    if not recent:
        print("data 파일이 없습니다 — 전송 생략")
        return
    text = build_message(recent[0], recent[1:])
    if "--dry-run" in sys.argv:
        print(text)
        return
    token, chat_id = load_env("TELEGRAM_BOT_TOKEN"), load_env("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID 없음 — 전송 생략")
        return
    print("텔레그램 전송 " + ("완료" if send_telegram(token, chat_id, text) else "실패"))


if __name__ == "__main__":
    main()
