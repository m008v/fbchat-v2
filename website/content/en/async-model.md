# Async application lifecycle

Opening a session, sending a message and running a listener all involve I/O. Use `await` in async code so the event loop can continue receiving messages while an operation is pending.

## Run a standalone script {#async-model-cli-application-entry-point}

Supply `FB_COOKIES` to the process as described in [Sessions](#session-from-cookies-to-datafb). Save this as `check_session.py` and run `python check_session.py`. It checks session access without sending messages.

```python
import asyncio

from fbchat_v2 import AccountTransport, EnvSessionStorage, TransportError, dataGetHome


async def check_session() -> None:
    async with AccountTransport():
        try:
            session = await dataGetHome(storage=EnvSessionStorage("FB_COOKIES"))
        except ValueError:
            raise RuntimeError("Check the FB_COOKIES format and account") from None
        except TransportError as exc:
            raise RuntimeError(exc.reason) from None
        if session is None:
            raise RuntimeError("Session unavailable")
        print("Session OK")


if __name__ == "__main__":
    asyncio.run(check_session())
```

The `async with` block closes connections on both success and failure. Make any additional calls for this account after checking `session` and before leaving the block.

## Work inside an existing event loop {#async-model-when-app-already-has-an-event-loop}

In a notebook that supports top-level `await`, import the function above and call it directly. In a web server, await the function from an async handler or start a bot during application startup.

```python
from check_session import check_session

await check_session()
```

Reserve `asyncio.run()` for the entry point of a standalone script. Create the transport, listener and tasks on the same event loop and close them before that loop stops.

## Limit concurrent tasks {#async-model-controlled-concurrency}

This example processes a small batch of independent read operations. Each operation is a no-argument function that returns a coroutine. At most three reads run at a time.

```python
import asyncio


async def read_batch(operations):
    slots = asyncio.Semaphore(3)

    async def read(operation):
        async with slots:
            return await asyncio.wait_for(operation(), timeout=15)

    tasks = [asyncio.create_task(read(op)) for op in operations]
    try:
        return await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
```

Results follow input order. If a read raises an exception or times out, the function cancels the rest and waits for cleanup. If an API returns `{"error": 1}`, check the result inside the operation and raise an exception to stop the batch. For a continuous event stream, use a [bounded queue](#mqtt-queue) instead of a list of tasks. To control send rates, use [SendRateLimit](#httpx-limits).

## Stop a listener and close resources {#async-model-shutdown}

1. Keep a reference to the task running `listener.connect_mqtt()`. Pass data from a synchronous callback to the loop with `loop.call_soon_threadsafe`.
2. Move blocking calls such as `wait_until_connected` off the event loop with `asyncio.to_thread`. Set a finite timeout and [check E2EE readiness](#e2ee-listener-start).
3. On shutdown, stop accepting new work, then cancel and await the listener task in `finally`. If you catch `CancelledError` for cleanup, re-raise it.
4. Close your HTTP and Redis clients after all tasks finish. Create a new E2EE listener for the next run.
