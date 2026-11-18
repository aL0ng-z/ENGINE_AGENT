"""同步宿主拥有的长生命周期异步事件循环。"""

import asyncio
import threading


class AsyncLoop:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(
            target=self.loop.run_forever, name="agent-async", daemon=True
        )
        self.thread.start()

    def run(self, coroutine):
        if self.thread is threading.current_thread():
            coroutine.close()
            raise RuntimeError("事件循环中的调用方必须使用异步接口")
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop).result()

    def close(self):
        if self.thread.is_alive():
            self.run(self.loop.shutdown_asyncgens())
            self.run(self.loop.shutdown_default_executor())
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join()
            self.loop.close()
