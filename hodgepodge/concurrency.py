import concurrent.futures
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Iterator, Optional

DEFAULT_MAX_THREADS = 4


@dataclass(frozen=True)
class Result:
    """
    The outcome of calling a function on an item: `error` is only set if the call failed.
    """
    item: Any
    value: Any = None
    error: Optional[Exception] = None


def map_with_threads(
        f: Callable[[Any], Any],
        items: Iterable[Any],
        max_threads: int = DEFAULT_MAX_THREADS) -> Iterator[Result]:
    """
    Call a function on each item using a pool of threads, and yield each result as it completes (i.e. in any order).

    Exceptions are returned along with the item that caused them, so that one failure doesn't stop the rest. Check
    `Result.error`, or failures will go unnoticed.

    If the caller stops iterating early, calls that haven't started yet are cancelled.
    """
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_threads) as executor:
        futures = {executor.submit(f, item): item for item in items}
        try:
            for future in concurrent.futures.as_completed(futures):
                item = futures[future]
                try:
                    result = Result(item=item, value=future.result())
                except Exception as e:
                    result = Result(item=item, error=e)
                yield result
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
