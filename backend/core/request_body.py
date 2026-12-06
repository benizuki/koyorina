import asyncio

from fastapi import HTTPException


async def request_body(request, limit: int) -> bytearray:
    data = bytearray()
    try:
        async with asyncio.timeout(30):
            async for chunk in request.stream():
                if len(data) + len(chunk) > limit:
                    raise HTTPException(413, "ファイルが大きすぎます。")
                data.extend(chunk)
    except TimeoutError:
        raise HTTPException(408, "送信に時間がかかっています。再度お試しください。") from None
    return data
