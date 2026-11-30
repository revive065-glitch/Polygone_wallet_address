# -*- coding: utf-8 -*-
"""홈페이지 '회사 현황' 자료 만들기 (블록체인 조회만 함)
- 슈세 참여 지갑(CC2C)의 SUT·테더 유입, 주정산, 따로 옮긴 돈을 날짜별로 집계
- 참여 지갑 보유량 추이(날짜별 잔액)
- 회사 지갑들의 최근 큰 이동(flows)
결과: data/status.json
GitHub Actions(.github/workflows/update.yml)가 매시간 실행. 노트북에서도: python tools/build_status.py
"""
import os, sys, json, time, datetime, requests
from collections import defaultdict

DAYS = int(sys.argv[1]) if len(sys.argv) > 1 else 120
FLOW_DAYS = 14
KEY = os.environ.get("ETHERSCAN_KEY") or "6R1X469D26ZTGUEMIVP599PPNXDIBBASE6"
CC2C = "0xaaa4d5dd26eb1a2afe5fd5fb529fc24cee89cc2c"
PAYOUT = "0xe6e7ec8dfbacc0dbfc8e838ff2a49a252ab4ff85"
MPC_VAULT = "0xf46e16da9cf96c19bfc5c5d550857c7a53ea7bc8"
TOK = {"USDT": ("0xc2132d05d31c914a87c6611c10748aeb04b58e8f", 6), "SUT": ("0x98965474ecbec2f532f1f780ee37b0b05f77ca55", 18)}
BY_ADDR = {v[0]: (k, v[1]) for k, v in TOK.items()}

# 회사 지갑 (별명은 추정)
COMPANY = {
    CC2C: "슈세 참여 지갑",
    PAYOUT: "정산 지급창구",
    MPC_VAULT: "MPC 금고",
    "0xd5ff3c616bf81242fc962ea73eacb8c65b8e2fae": "회사 운영지갑 A",
    "0x2c0d0692180c6c07b9d0072af742a13a744e1bb1": "회사 운영지갑 B",
    "0xb2e2f25f6ce26b5c36159165a75ebffe1cfa557c": "가스비 공급 지갑",
    "0xe141d4acdeb79439285502a1c0c3468083e5ec3d": "회사 Safe 금고①",
    "0xb204bed002fcc13a991c8801a410616470fcea58": "회사 Safe 금고②",
    "0x7cc2f8914b4d77b68355757286f146373f4bf7ad": "중앙 금고",
    "0xc4e930fccd0c9638c4c6629cc8c3724f9a233ece": "회사 SUT 분배허브",
    "0x686a2630ab724f07a1a1de7e2590efb621c5a6a6": "회사 SUT 매도지갑",
}
# 큰 이동을 지켜볼 지갑 (참여 지갑은 따로 처리)
WATCH = [a for a in COMPANY if a not in (CC2C, PAYOUT)]
KNOWN = {
    "0x0d0707963952f2fba59dd06f2b425ace40b492fe": "Gate 거래소",
    "0xed9ab5bc05a0152b9dc2f7902e8369af7bc18771": "Bitget 거래소",
    "0xd48c8234e98964833c2ca88bf34e551b81732e3f": "Bitget 입금주소",
    "0xf122b81a1f49d7d94e4267620cb8dff2cf303868": "Gate 입금주소",
    "0x092295c92bab5e734c4a60dbc0f0ffdcdfc4e165": "SUT 시장 (유니스왑)",
    "0x67366782805870060151383f4bbff9dab53e5cd6": "SUT 시장 (유니스왑)",
    "0xf977814e90da44bfa03b6295a0616a897441acec": "Binance 거래소",
}
MIN = {"USDT": 10_000, "SUT": 50_000}   # 이보다 작은 이동은 목록에서 뺌

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
OUT = os.path.join(ROOT, "data", "status.json")
KST = datetime.timezone(datetime.timedelta(hours=9))


def api(**p):
    p.update(chainid=137, apikey=KEY)
    for i in range(6):
        try:
            r = requests.get("https://api.etherscan.io/v2/api", params=p, timeout=40).json()
            res = r.get("result")
            if isinstance(res, list) or str(res).isdigit(): return res
            if "No transactions" in str(r.get("message")) + str(res): return []
        except Exception: pass
        time.sleep(2 * (i + 1))
    raise RuntimeError(f"조회 실패: {p.get('action')} {p.get('address')}")


RPC = ["https://polygon.drpc.org", "https://polygon-bor-rpc.publicnode.com", "https://1rpc.io/matic"]

def eth_call(to, data):
    for i in range(6):
        u = RPC[i % len(RPC)]
        try:
            r = requests.post(u, json={"jsonrpc": "2.0", "id": 1, "method": "eth_call",
                                       "params": [{"to": to, "data": data}, "latest"]}, timeout=20).json()
            if r.get("result") not in (None, "0x"): return r["result"]
        except Exception: pass
        time.sleep(1 + i)
    return None

def balance(token, a):
    addr, dec = TOK[token]
    r = eth_call(addr, "0x70a08231" + a[2:].rjust(64, "0"))
    return None if r is None else round(int(r, 16) / 10 ** dec, 2)

def sut_price():
    r = eth_call("0x092295c92bab5e734c4a60dbc0f0ffdcdfc4e165", "0x3850c7bd")
    if not r: return None
    t = int(r[66:130], 16)
    if t >= 2 ** 255: t -= 2 ** 256
    return round(1.0001 ** t * 1e12, 5)

def dt(ts): return datetime.datetime.fromtimestamp(int(ts), KST)
def day(ts): return dt(ts).strftime("%Y-%m-%d")
def label(a): return COMPANY.get(a) or KNOWN.get(a) or ""


def fetch_all(address, token, start_ts):
    addr, dec = TOK[token]
    blk = int(api(module="block", action="getblocknobytime", timestamp=int(start_ts), closest="after"))
    rows = {}
    while True:
        r = api(module="account", action="tokentx", address=address, contractaddress=addr,
                startblock=blk, sort="asc", page=1, offset=1000)
        for x in r: rows[(x["hash"], x.get("logIndex"), x["from"], x["to"], x["value"])] = x
        print(f"  {token}: {len(rows):,}건 (~{day(r[-1]['timeStamp']) if r else '-'})", flush=True)
        if len(r) < 1000: break
        nb = int(r[-1]["blockNumber"])
        if nb == blk: break
        blk = nb; time.sleep(0.25)
    return [(x, int(x["value"]) / 10 ** dec) for x in rows.values()]


def flow_item(x, token, v, kind):
    f, t = x["from"].lower(), x["to"].lower()
    return {"ts": int(x["timeStamp"]), "t": dt(x["timeStamp"]).strftime("%m-%d %H:%M"), "tok": token, "amt": round(v),
            "f": f, "fl": label(f), "to": t, "tl": label(t), "k": kind, "tx": x["hash"],
            "id": f'{x["hash"]}:{f}:{t}:{x["value"]}'}


def main():
    now = datetime.datetime.now(KST)
    start = (now - datetime.timedelta(days=DAYS)).replace(hour=0, minute=0, second=0, microsecond=0)
    flow_from = (now - datetime.timedelta(days=FLOW_DAYS)).timestamp()
    d = defaultdict(lambda: {"sut_in": 0.0, "sut_n": 0, "usdt_in": 0.0, "usdt_n": 0, "pay": 0.0, "mpc": 0.0, "other_out": 0.0})
    net = defaultdict(lambda: {"USDT": 0.0, "SUT": 0.0})
    big, flows = [], {}
    for token in ("SUT", "USDT"):
        for x, v in fetch_all(CC2C, token, start.timestamp()):
            if v <= 0: continue
            k = day(x["timeStamp"]); f, t = x["from"].lower(), x["to"].lower()
            if t == CC2C: net[k][token] += v
            if f == CC2C: net[k][token] -= v
            recent = int(x["timeStamp"]) >= flow_from
            if t == CC2C and f not in COMPANY:
                d[k][f"{token.lower()}_in"] += v; d[k][f"{token.lower()}_n"] += 1
                if recent and v >= MIN[token] * 5: fi = flow_item(x, token, v, "in"); flows[fi["id"]] = fi
            elif f == CC2C:
                kind = "pay" if t == PAYOUT else "mpc" if t == MPC_VAULT else "move"
                if token == "USDT":
                    d[k]["pay" if kind == "pay" else "mpc" if kind == "mpc" else "other_out"] += v
                    if kind == "move":
                        big.append({"date": k, "time": dt(x["timeStamp"]).strftime("%H:%M"), "amount": round(v), "to": t, "tx": x["hash"]})
                if recent and v >= MIN[token]: fi = flow_item(x, token, v, kind); flows[fi["id"]] = fi

    # 다른 회사 지갑들의 최근 큰 이동
    for w in WATCH:
        try:
            r = api(module="account", action="tokentx", address=w, sort="desc", page=1, offset=300)
        except RuntimeError as e:
            print("  건너뜀:", e); continue
        for x in r:
            c = x["contractAddress"].lower()
            if c not in BY_ADDR or int(x["timeStamp"]) < flow_from: continue
            token, dec = BY_ADDR[c]; v = int(x["value"]) / 10 ** dec
            if v < MIN[token]: continue
            f, t = x["from"].lower(), x["to"].lower()
            if CC2C in (f, t): continue  # 참여 지갑 쪽은 위에서 처리
            kind = ("pay" if t == PAYOUT else "sell" if t in KNOWN and "시장" in KNOWN[t] else "exch" if t in KNOWN
                    else "int" if f in COMPANY and t in COMPANY
                    else "recv" if t in COMPANY else "move")
            fi = flow_item(x, token, v, kind); flows[fi["id"]] = fi
        time.sleep(0.3)

    days, cur = [], start
    while cur.date() <= now.date():
        k = cur.strftime("%Y-%m-%d"); v = d.get(k, d[k])
        days.append([k, round(v["sut_in"]), v["sut_n"], round(v["usdt_in"]), v["usdt_n"], round(v["pay"]), round(v["mpc"]), round(v["other_out"])])
        cur += datetime.timedelta(days=1)

    snap = {f"{a}:{t}": balance(t, a) for a in COMPANY for t in ("USDT", "SUT")}
    # 참여 지갑 날짜별 잔액 (오늘 잔액에서 거꾸로 계산)
    hist, bu, bs = [], snap.get(f"{CC2C}:USDT"), snap.get(f"{CC2C}:SUT")
    if bu is not None and bs is not None:
        for row in reversed(days):
            k = row[0]; hist.append([k, round(bu), round(bs)])
            bu -= net[k]["USDT"]; bs -= net[k]["SUT"]
        hist.reverse()
    try: krw = float(requests.get("https://api.upbit.com/v1/ticker", params={"markets": "KRW-USDT"}, timeout=10).json()[0]["trade_price"])
    except Exception: krw = None
    fl = sorted(flows.values(), key=lambda z: -z["ts"])[:150]
    out = {"updated": now.strftime("%Y-%m-%d %H:%M"), "bal": snap, "krw": krw, "px": sut_price(),
           "cols": ["날짜", "SUT유입", "SUT건수", "USDT유입", "USDT건수", "정산지급", "MPC금고", "기타출금"],
           "days": days, "hist": hist, "other_out": big, "flows": fl}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(out, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print(f"저장: {os.path.abspath(OUT)} ({len(days)}일, 이동 {len(fl)}건)")


if __name__ == "__main__":
    main()
