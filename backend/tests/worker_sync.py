"""同步排空计算队列，便于在测试里确定性地驱动 worker 逻辑。"""
from src.services import executor


def drain(max_jobs=20):
    processed = []
    for _ in range(max_jobs):
        job = executor.claim()
        if job is None:
            break
        executor.execute(job)
        processed.append(job[0])
    return processed
