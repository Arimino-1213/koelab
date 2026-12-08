"""読み上げ（interactions 形式）で Gemini に送る中身の形を確かめる試験。
本物の API とキーは使わない（返事はこの試験がまねて返す）。

  python -X utf8 tests/tts_request.test.py      （Playwright の Chromium が要る）

見ること
  - 2人の掛け合い：speech_config が {speakers: [{speaker, voice}]} で、mode を含まない
    （2026-12-08 に API が mode を 400 で断るようになり、2人の生成が止まっていた）
  - 台本の各行の speech_metadata の speaker が、speech_config の speakers の名前と同じ
  - 1人の語り：speech_config が [{voice}]
  - 返事（steps[].type=model_output の audio）から声を取り出して、結果を出せる
"""
import asyncio, base64, functools, http.server, io, json, math, pathlib, struct, sys, threading, wave

from playwright.async_api import async_playwright

ROOT = pathlib.Path(__file__).resolve().parent.parent


def wav_b64():
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000)
        frames = bytearray()
        for k in range(2):
            frames += b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * 200 * i / 24000))) for i in range(24000))
            frames += b"\x00\x00" * 12000
        w.writeframes(bytes(frames))
    return base64.b64encode(buf.getvalue()).decode()


AUDIO = wav_b64()


def serve():
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a): pass
    handler = functools.partial(Quiet, directory=str(ROOT))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


async def run(mode):
    sent = []

    async def route(r):
        u = r.request.url
        if u.endswith("/v1beta/interactions"):
            body = json.loads(r.request.post_data)
            sent.append(body)
            sc = body["generation_config"]["speech_config"]
            if isinstance(sc, dict) and "mode" in sc:  # 2026-12 の本物の API と同じ断り方
                await r.fulfill(status=400, content_type="application/json",
                                body=json.dumps({"error": {"message": "Unknown parameter 'mode' at 'generation_config.speech_config'."}}))
                return
            await r.fulfill(status=200, content_type="application/json", body=json.dumps(
                {"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "audio", "mime_type": "audio/wav", "data": AUDIO}]}]}))
        elif "generativelanguage" in u:  # 字幕合わせの文字起こしは使えないことにする（間から合わせる）
            await r.fulfill(status=503, content_type="application/json", body=json.dumps({"error": {"message": "試験では使えません"}}))
        else:
            await r.continue_()

    srv = serve()
    try:
        async with async_playwright() as p:
            b = await p.chromium.launch()
            ctx = await b.new_context()
            await ctx.add_init_script("localStorage.setItem('koelab.key', 'TEST-ONLY-NOT-A-KEY'); localStorage.setItem('koelab.ttsModel', 'gemini-3.8-flash-tts');")
            pg = await ctx.new_page()
            errs = []
            pg.on("pageerror", lambda e: errs.append(str(e)))
            await pg.route("**/*", route)
            await pg.goto(f"http://127.0.0.1:{srv.server_address[1]}/index.html")
            await pg.click("[data-tab=tts]")
            await pg.click(f'[data-mode="{mode}"]')
            await pg.click("#ttsGen")
            await pg.wait_for_function("() => { const s = document.getElementById('ttsStatus'); return s.classList.contains('err') || /できました/.test(s.textContent); }", timeout=30000)
            status = await pg.evaluate("document.getElementById('ttsStatus').textContent")
            shown = await pg.evaluate("!document.getElementById('ttsResult').classList.contains('hidden')")
            await b.close()
    finally:
        srv.shutdown()
    return sent, status, shown, errs


def main():
    bad = []
    sent, status, shown, errs = asyncio.run(run(2))
    sc = sent[-1]["generation_config"]["speech_config"] if sent else None
    if not isinstance(sc, dict) or "mode" in sc or not isinstance(sc.get("speakers"), list) or len(sc["speakers"]) != 2:
        bad.append(f"2人：speech_config の形が違う {sc}")
    else:
        names = {s["speaker"] for s in sc["speakers"]}
        used = {a["speaker"] for c in sent[-1]["input"][0]["content"] for a in c["annotations"] if a.get("type") == "speech_metadata"}
        if not used or not used <= names: bad.append(f"2人：行の話者 {used} が speakers {names} にない")
        if any(not s.get("voice") for s in sc["speakers"]): bad.append("2人：voice が空")
    if not shown or "できました" not in status: bad.append(f"2人：結果が出ない（{status}）")
    if errs: bad.append(f"2人：JS のエラー {errs}")

    sent, status, shown, errs = asyncio.run(run(1))
    sc = sent[-1]["generation_config"]["speech_config"] if sent else None
    if not (isinstance(sc, list) and len(sc) == 1 and sc[0].get("voice") and set(sc[0]) == {"voice"}):
        bad.append(f"1人：speech_config の形が違う {sc}")
    if not shown or "できました" not in status: bad.append(f"1人：結果が出ない（{status}）")
    if errs: bad.append(f"1人：JS のエラー {errs}")

    for x in bad: print("×", x)
    print("すべて成功" if not bad else f"× {len(bad)} 件")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
