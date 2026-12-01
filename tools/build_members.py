# -*- coding: utf-8 -*-
"""홈페이지 '참여 인원' 자료 만들기 (블록체인 조회만 함)
- 참여 지갑(CC2C)에 테더·SUT를 보낸 회원 지갑 수 (회사 지갑 제외)
- 정산 지급창구(PAYOUT)에서 주정산을 받은 지갑 수
지갑 수 = 사람 수가 아님 (한 사람이 지갑 여러 개, 대리 입금 등). 대략의 규모를 보는 용도.

처음에는 전체 기록을 다 읽고(수십만 건, 오래 걸림), 이후엔 지난번 이후 새 기록만 읽는다.
중간 상태: tools/cache/members_state.json.gz (저장소에는 안 올리고 GitHub Actions 캐시에 보관)
결과: data/members.json
"""
import os, sys, json, gzip, time, datetime, threading, requests

KEY = os.environ.get("ETHERSCAN_KEY") or "6R1X469D26ZTGUEMIVP599PPNXDIBBASE6"
CC2C = "0xaaa4d5dd26eb1a2afe5fd5fb529fc24cee89cc2c"
PAYOUT = "0xe6e7ec8dfbacc0dbfc8e838ff2a49a252ab4ff85"
TOK = {"USDT": "0xc2132d05d31c914a87c6611c10748aeb04b58e8f", "SUT": "0x98965474ecbec2f532f1f780ee37b0b05f77ca55"}
COMPANY = {CC2C, PAYOUT, "0xf46e16da9cf96c19bfc5c5d550857c7a53ea7bc8",
           "0xd5ff3c616bf81242fc962ea73eacb8c65b8e2fae", "0x2c0d0692180c6c07b9d0072af742a13a744e1bb1",
           "0xb2e2f25f6ce26b5c36159165a75ebffe1cfa557c", "0xe141d4acdeb79439285502a1c0c3468083e5ec3d",
           "0xb204bed002fcc13a991c8801a410616470fcea58", "0x7cc2f8914b4d77b68355757286f146373f4bf7ad",
           "0xc4e930fccd0c9638c4c6629cc8c3724f9a233ece", "0x686a2630ab724f07a1a1de7e2590efb621c5a6a6",
           "0x0000000000000000000000000000000000000000"}
# 읽을 기록: (이름, 지갑, 토큰, 방향, 시작일)  in = 그 지갑으로 들어온 것, out = 그 지갑에서 나간 것
# SUT 입금은 2025년 초에 수십만 건이 몰려 있어 참여가 본격화된 2025-12부터 읽음
SRC = [("dep_u", CC2C, "USDT", "in", None), ("dep_s", CC2C, "SUT", "in", "2025-12-01"), ("pay", PAYOUT, "USDT", "out", None)]

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
STATE = os.path.join(ROOT, "tools", "cache", "members_state.json.gz")
OUT = os.path.join(ROOT, "data", "members.json")
KST = datetime.timezone(datetime.timedelta(hours=9))
D0 = datetime.date(2025, 1, 1)
TIME_LIMIT = float(os.environ.get("TIME_LIMIT_MIN", "300")) * 60   # 이 시간 넘으면 중간 저장하고 끝냄
T_START = time.time()
LOCK = threading.Lock()


def api(**p):
    p.update(chainid=137, apikey=KEY)
    for i in range(8):
        try:
            r = requests.get("https://api.etherscan.io/v2/api", params=p, timeout=60).json()
            res = r.get("result")
            if isinstance(res, list) or str(res).isdigit(): return res
            if "No transactions" in str(r.get("message")) + str(res): return []
        except Exception: pass
        time.sleep(2 * (i + 1))
    raise RuntimeError(f"조회 실패: {p.get('address')}")


def dnum(ts): return (datetime.datetime.fromtimestamp(int(ts), KST).date() - D0).days
def ddate(n): return D0 + datetime.timedelta(days=n)
def wnum(n): return n - ddate(n).weekday()          # 그 주 월요일의 날짜 번호


def load():
    if os.path.exists(STATE):
        with gzip.open(STATE, "rt", encoding="utf-8") as f: return json.load(f)
    return {"blk": {}, "edge": {}, "dep": {}, "pay": {}, "wk": {}, "wkc": {}}


def save(s):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    tmp = STATE + ".tmp"
    with gzip.open(tmp, "wt", encoding="utf-8") as f: json.dump(s, f, separators=(",", ":"))
    os.replace(tmp, STATE)


def note(m, a, d):
    """m[a] = [처음 날, 마지막 날, 건수]"""
    v = m.get(a)
    if v is None: m[a] = [d, d, 1]
    else:
        if d < v[0]: v[0] = d
        if d > v[1]: v[1] = d
        v[2] += 1


def week_add(s, w, kind, a):
    wk = s["wk"].setdefault(str(w), {"d": [], "p": []})
    sets = s.setdefault("_sets", {})
    st = sets.setdefault(f"{w}:{kind}", set(wk[kind]))
    st.add(a)


def run_source(s, name, wallet, token, way, start):
    """지난번 이후 기록을 읽어 상태에 반영. 시간이 다 되면 False."""
    if name not in s["blk"] and start:
        ts = int(datetime.datetime.fromisoformat(start).replace(tzinfo=KST).timestamp())
        s["blk"][name] = int(api(module="block", action="getblocknobytime", timestamp=ts, closest="after"))
    blk = s["blk"].get(name, 0)
    edge = set(s["edge"].get(name, []))     # 마지막 블록에서 이미 센 거래 (중복 방지)
    n_new, pages = 0, 0
    while True:
        if time.time() - T_START > TIME_LIMIT:
            print(f"  {name}: 시간 제한, 다음에 이어서", flush=True); return False
        r = api(module="account", action="tokentx", address=wallet, contractaddress=TOK[token],
                startblock=blk, sort="asc", page=1, offset=1000)
        last_blk = blk
        LOCK.acquire()
        for x in r:
            f, t = x["from"].lower(), x["to"].lower()
            b = int(x["blockNumber"]); key = f'{x["hash"]}:{f}:{t}:{x["value"]}'
            if b < blk or key in edge: continue
            if b > last_blk: last_blk, edge = b, set()
            edge.add(key)
            if int(x["value"]) == 0: continue
            if way == "in" and (t != wallet or f in COMPANY): continue
            if way == "out" and (f != wallet or t in COMPANY): continue
            who = f if way == "in" else t
            d = dnum(x["timeStamp"])
            note(s["dep" if name.startswith("dep") else "pay"], who, d)
            week_add(s, wnum(d), "d" if name.startswith("dep") else "p", who)
            n_new += 1
        s["blk"][name], s["edge"][name] = last_blk, sorted(edge)
        if last_blk == blk and len(r) >= 1000:   # 한 블록에 1000건 넘게 몰린 경우: 다음 블록으로
            s["blk"][name] = blk + 1; s["edge"][name] = []; edge = set()
        LOCK.release()
        pages += 1
        if r and (pages % 25 == 0 or len(r) < 1000):
            print(f"  {name}: +{n_new:,}건 (~{ddate(dnum(r[-1]['timeStamp']))})", flush=True)
        if len(r) < 1000: return True
        blk = s["blk"][name]
        time.sleep(0.25)


def flush_weeks(s, today, compact):
    """주별 지갑 목록을 저장 형태로. 전체 읽기가 끝난 뒤엔 지난 주보다 오래된 주는 숫자만 남김."""
    for k, st in s.pop("_sets", {}).items():
        w, kind = k.split(":"); s["wk"][w][kind] = sorted(st)
    keep = wnum(today) - 7
    for w in list(s["wk"]):
        wk = s["wk"][w]
        if compact and int(w) < keep:
            old = s["wkc"].get(w, [0, 0])
            s["wkc"][w] = [max(old[0], len(wk["d"])), max(old[1], len(wk["p"]))]
            del s["wk"][w]


def build_out(s, today, done):
    dep, pay = s["dep"], s["pay"]
    weeks = {}
    for w, (a, b) in s["wkc"].items(): weeks[int(w)] = [a, b]
    for w, wk in s["wk"].items(): weeks[int(w)] = [len(wk["d"]), len(wk["p"])]
    new = {}
    for v in dep.values(): new[wnum(v[0])] = new.get(wnum(v[0]), 0) + 1
    rows = []
    for w in sorted(set(weeks) | set(new)):
        a, b = weeks.get(w, [0, 0])
        rows.append([ddate(w).isoformat(), new.get(w, 0), a, b])
    cnt = lambda m, days: sum(1 for v in m.values() if v[1] >= today - days + 1)
    both = sum(1 for a in pay if a in dep)
    # 참여금을 아주 많이 보낸 주소 (거래소·대리 입금으로 보임)
    heavy = sorted(((v[2], a) for a, v in dep.items()), reverse=True)[:10]
    return {
        "updated": datetime.datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
        "complete": done,
        "pending": [n for n, *_ in SRC if not s.get("ok", {}).get(n)],   # 아직 처음 읽기가 안 끝난 기록
        "dep_total": len(dep), "pay_total": len(pay), "both": both,
        "pay_7": cnt(pay, 7), "pay_14": cnt(pay, 14), "pay_30": cnt(pay, 30),
        "dep_7": cnt(dep, 7), "dep_30": cnt(dep, 30),
        "pay_first": ddate(min(v[0] for v in pay.values())).isoformat() if pay else None,
        "dep_first": ddate(min(v[0] for v in dep.values())).isoformat() if dep else None,
        "cols": ["주(월)", "새 지갑", "참여금 보낸 지갑", "주정산 받은 지갑"],
        "weeks": rows,
        "heavy": [[a, n] for n, a in heavy],
    }


def main():
    s = load()
    today = (datetime.datetime.now(KST).date() - D0).days
    print("이어서 읽기" if s["blk"] else "처음부터 전체 읽기 (오래 걸림)", flush=True)
    ok = {}
    def work(name, wallet, token, way, start):
        try: ok[name] = run_source(s, name, wallet, token, way, start)
        except Exception as e:
            print(f"  {name} 중단:", e, flush=True); ok[name] = False
    th = [threading.Thread(target=work, args=a) for a in SRC]
    for t in th: t.start(); time.sleep(0.5)
    last = time.time()
    while any(t.is_alive() for t in th):    # 10분마다 중간 저장 (도중에 꺼져도 이어서 읽게)
        time.sleep(3)
        if time.time() - last > 600:
            with LOCK: flush_weeks(s, today, False); save(s)
            print("  중간 저장", flush=True); last = time.time()
    done = all(ok.get(n) for n, *_ in SRC)
    s.setdefault("ok", {}).update({n: bool(ok.get(n)) or s["ok"].get(n, False) for n, *_ in SRC})
    s["complete"] = s.get("complete") or done
    flush_weeks(s, today, s["complete"])
    save(s)
    out = build_out(s, today, s["complete"])
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(out, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print(f"저장: 참여금 보낸 지갑 {out['dep_total']:,} · 주정산 받은 지갑 {out['pay_total']:,} · 최근 7일 주정산 {out['pay_7']:,} · 완료={out['complete']}")


if __name__ == "__main__":
    main()
