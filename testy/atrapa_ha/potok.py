"""Uruchamiane w kontenerze testowym: tekst przez potok Assist, jak z zegarka.

    python potok.py TOKEN "wypowiedź" ...   -> JSON z mową każdej odpowiedzi
"""

import asyncio
import json
import sys

import aiohttp


async def main(token, teksty):
    async with aiohttp.ClientSession() as sesja, sesja.ws_connect("http://127.0.0.1:8123/api/websocket") as ws:
        await ws.receive_json()
        await ws.send_json({"type": "auth", "access_token": token})
        await ws.receive_json()

        async def wynik(nr, dane):
            await ws.send_json({"id": nr, **dane})
            while (odp := await ws.receive_json())["type"] != "result" or odp["id"] != nr:
                pass
            assert odp["success"], odp
            return odp["result"]

        potok = await wynik(1, {
            "type": "assist_pipeline/pipeline/create", "name": "Test", "language": "pl",
            "conversation_engine": "conversation.atrapa", "conversation_language": "pl",
            "stt_engine": None, "stt_language": None, "tts_engine": None, "tts_language": None,
            "tts_voice": None, "wake_word_entity": None, "wake_word_id": None,
        })
        mowa = []
        for nr, tekst in enumerate(teksty, 2):
            await wynik(nr, {
                "type": "assist_pipeline/run", "start_stage": "intent", "end_stage": "intent",
                "pipeline": potok["id"], "input": {"text": tekst},
            })
            while (zd := (await ws.receive_json())["event"])["type"] != "intent-end":
                assert zd["type"] != "error", zd
            mowa.append(zd["data"]["intent_output"]["response"]["speech"]["plain"]["speech"])
            while (await ws.receive_json())["event"]["type"] != "run-end":
                pass
        await wynik(99, {"type": "assist_pipeline/pipeline/delete", "pipeline_id": potok["id"]})
        print(json.dumps(mowa))


asyncio.run(main(sys.argv[1], sys.argv[2:]))
