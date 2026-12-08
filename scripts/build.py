#!/usr/bin/env python3
"""
把「TPE Bats 直播管理工具」（Render）的「行事曆」「培訓隊」兩個分頁抽出來，
組成純靜態的 index.html（給 GitHub Pages 用，開啟不需要等 Render 喚醒）。

來源優先順序：
  1. --source-file 指定的本機檔案（測試用）
  2. Render 網站 https://tpe-bats-live.onrender.com/
  3. GitHub raw（tpe-bats-live 的 static/index.html，Render 失敗時備援）

任何驗證失敗都會 exit 1，已發布的舊版頁面維持不變。
只使用 Python 標準庫。
"""
import argparse
import datetime
import hashlib
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
RENDER_URL = "https://tpe-bats-live.onrender.com/"
RAW_URL = "https://raw.githubusercontent.com/mastalk1024/tpe-bats-live/main/static/index.html"
TZ = datetime.timezone(datetime.timedelta(hours=8))  # 台灣時間

# 來源頁面必須包含的片段，缺任何一個就視為來源改版 / 抓到錯誤頁，不發布。
REQUIRED = [
    'id="tab-ct"', 'id="tab-calendar"', 'id="cal-frame"', 'id="ct-t"', 'id="ct-s"',
    "const CT_SCHEDULE", "const CT_TRAINING", "const CT_ROSTER", "const CT_GROUPS",
    "function renderSchedule", "function renderTraining", "function renderRoster",
    "function renderGroups", "function ctSwitch", "function calSwitch",
]


def fetch(url, tries, timeout):
    """抓網頁；Render 免費方案休眠後喚醒要 30～60 秒，所以 timeout 設長一點並重試。"""
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(
                f"{url}?t={int(time.time())}",
                headers={"User-Agent": "tpe-bats-sync/1.0", "Cache-Control": "no-cache"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8")
        except Exception as e:  # noqa: BLE001
            last = e
            print(f"[warn] {url} 第 {i + 1}/{tries} 次失敗：{e}", file=sys.stderr)
            if i < tries - 1:
                time.sleep(5 * (i + 1))
    raise RuntimeError(f"{url} 抓取失敗：{last}")


def cut_function(js, signature):
    """取出 `signature {` 開頭、到第一個位於行首的 `}` 為止的函式。"""
    start = js.index(signature)
    end = js.index("\n}\n", start) + 3
    return js[start:end]


def extract(html):
    """從來源頁面抽出 CSS、兩個分頁的 HTML、對應的 JS。缺東西就丟 ValueError。"""
    for token in REQUIRED:
        if token not in html:
            raise ValueError(f"來源頁面缺少：{token}")

    css_m = re.search(r"<style>(.*?)</style>", html, re.S)
    if not css_m:
        raise ValueError("找不到 <style>")
    css = css_m.group(1)

    panel_start = html.index("<!-- 國家培訓隊 -->")
    cal_marker = html.index("<!-- 行事曆 -->", panel_start)
    script_start = html.index("<script>", cal_marker)
    panels = html[panel_start:script_start]

    script_end = html.index("</script>", script_start)
    main_js = html[script_start + len("<script>"):script_end]

    ct_start = main_js.index("// ===== 國家培訓隊 =====")
    ends = [main_js.find(m, ct_start) for m in (
        "document.addEventListener('DOMContentLoaded'",
        "// 頁面載入時自動檢查 Token 狀態",
    )]
    ends = [e for e in ends if e != -1]
    ct_end = min(ends) if ends else len(main_js)
    ct_js = main_js[ct_start:ct_end]

    js = "\n".join([
        cut_function(main_js, "function setLog("),
        cut_function(main_js, "function calSwitch("),
        ct_js,
    ])
    return css, panels, js


def get_source(args):
    if args.source_file:
        html = pathlib.Path(args.source_file).read_text(encoding="utf-8")
        extract(html)
        return html, "local-file"
    for label, url, tries, timeout in (
        ("render", RENDER_URL, 3, 70),
        ("github-raw", RAW_URL, 3, 30),
    ):
        try:
            html = fetch(url, tries, timeout)
            extract(html)  # 驗證內容
            return html, label
        except Exception as e:  # noqa: BLE001
            print(f"[warn] 來源 {label} 不可用：{e}", file=sys.stderr)
    raise SystemExit("所有來源都失敗，未更新頁面")


def node_check(page):
    """用 node --check 檢查所有內嵌 script 的語法（沒有 node 就略過）。"""
    node = shutil.which("node")
    if not node:
        print("[warn] 找不到 node，略過語法檢查", file=sys.stderr)
        return
    scripts = re.findall(r"<script>(.*?)</script>", page, re.S)
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
        f.write("\n;\n".join(scripts))
        path = f.name
    r = subprocess.run([node, "--check", path], capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"產生的頁面 JS 語法錯誤，未更新：\n{r.stderr}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source-file", help="改用本機檔案當來源（測試用）")
    args = ap.parse_args()

    html, label = get_source(args)
    css, panels, js = extract(html)

    now = datetime.datetime.now(TZ)
    built = {
        "epoch": int(now.timestamp()),
        "at": now.isoformat(timespec="seconds"),
        "display": now.strftime("%m/%d %H:%M"),
        "source": label,
    }
    source_names = {"render": "Render", "github-raw": "GitHub", "local-file": "本機"}

    panels = panels.replace(
        '<div id="tab-calendar" class="panel">', '<div id="tab-calendar" class="panel active">', 1
    )

    page = (ROOT / "template.html").read_text(encoding="utf-8")
    # 先換小的標記，最後才塞大段來源內容，避免來源內容裡出現同名標記。
    page = (
        page.replace("__BUILT_JSON__", json.dumps(built, ensure_ascii=False))
        .replace("__BUILT_DISPLAY__", built["display"])
        .replace("__SOURCE_LABEL__", source_names.get(label, label))
        .replace("/*__CSS__*/", css)
        .replace("<!--__PANELS__-->", panels)
        .replace("/*__JS__*/", js)
    )

    if len(page) < 30000:
        raise SystemExit(f"產生的頁面太小（{len(page)} bytes），疑似抓到錯誤內容，未更新")
    node_check(page)

    content_hash = hashlib.sha256((css + panels + js).encode("utf-8")).hexdigest()[:12]
    version = {
        "built_at": built["at"],
        "built_epoch": built["epoch"],
        "source": label,
        "content_hash": content_hash,
    }

    (ROOT / "index.html").write_text(page, encoding="utf-8")
    (ROOT / "version.json").write_text(
        json.dumps(version, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"OK  source={label}  hash={content_hash}  built_at={built['at']}  size={len(page)}")


if __name__ == "__main__":
    main()
