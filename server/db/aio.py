"""把同步 DB 调用卸载到线程池的统一入口。

服务端是单事件循环。crud.* 是同步 sqlite3,直接在 async 处理器里调用会独占事件
循环,拖住所有命令派发。凡是从 async 代码里调同步 DB,都经本模块的 run_db 丢到线程池。

约定:
  - 只包**最外层**调用 —— crud 内部再调 crud 仍同步、在同一线程同一连接里跑,不要二次包裹。
  - 一个处理器里连续多次 crud,优先包成一个本地同步函数一次 run_db,减少线程跳转。

    def _work():
        a = crud.foo()
        b = crud.bar(a)
        return a, b
    a, b = await run_db(_work)
"""
import asyncio


async def run_db(fn, /, *args, **kwargs):
    """在默认线程池里执行同步 DB 函数 fn(*args, **kwargs) 并返回其结果。"""
    return await asyncio.to_thread(fn, *args, **kwargs)
