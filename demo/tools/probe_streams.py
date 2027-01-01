"""探测电台流是否真的能播：拉 m3u8 → 解析子列表 → 下载第一个音频分片。
用法: .venv/bin/python tools/probe_streams.py [stations.json]
"""
import json
import sys
from pathlib import Path
from urllib.parse import urljoin

import httpx

UA = {"User-Agent": "BabaRadio/1.0 (podcast client)"}


def probe(url: str, client: httpx.Client) -> str:
    try:
        if ".m3u8" not in url:
            with client.stream("GET", url) as r:
                n = 0
                for chunk in r.iter_bytes():
                    n += len(chunk)
                    if n > 16000:
                        break
                return f"OK 直链 {r.status_code} 收到{n}字节" if n > 16000 else f"FAIL 直链 {r.status_code} 只有{n}字节"
        for _ in range(3):  # 最多跟两层子列表
            r = client.get(url)
            lines = [l.strip() for l in r.text.splitlines() if l.strip() and not l.startswith("#")]
            if not lines:
                return f"FAIL 列表为空 {r.status_code}"
            nxt = urljoin(str(r.url), lines[0])
            if ".m3u8" in nxt.split("?")[0]:
                url = nxt
                continue
            seg = client.get(urljoin(str(r.url), lines[-1]))
            ok = seg.status_code == 200 and len(seg.content) > 4000
            return f"{'OK' if ok else 'FAIL'} HLS 分片{seg.status_code} {len(seg.content)}字节"
        return "FAIL 列表嵌套过深"
    except Exception as e:  # noqa: BLE001
        return f"FAIL {type(e).__name__}"


def main():
    path = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent.parent / "data" / "stations.json")
    stations = json.loads(path.read_text("utf-8"))
    with httpx.Client(timeout=10, follow_redirects=True, headers=UA) as c:
        for s in stations:
            print(f"{s['name']:<10} {probe(s['url'], c)}  {s['url']}")


if __name__ == "__main__":
    main()
