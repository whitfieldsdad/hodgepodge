from typing import Any, Iterable, Iterator, Optional, Tuple


def iter_chunks(iterable: Iterable[Any], chunk_size: int) -> Iterator[Tuple[Any, ...]]:
    """
    Iterate over `iterable` in chunks of `chunk_size` elements.

    If the number of elements isn't a multiple of `chunk_size`, the last chunk holds the remaining elements (e.g. 13
    elements in chunks of 5 are split into chunks of 5, 5, and 3 elements).
    """
    if chunk_size < 1:
        raise ValueError(f'chunk_size must be at least 1 (got {chunk_size})')

    chunk = []
    for item in iterable:
        chunk.append(item)
        if len(chunk) == chunk_size:
            yield tuple(chunk)
            chunk = []
    if chunk:
        yield tuple(chunk)


def iter_pairwise(iterable: Iterable[Any]) -> Iterator[Tuple[Any, Optional[Any]]]:
    """
    Iterate over `iterable` in pairs of consecutive elements.
    """
    iterable = iter(iterable)

    try:
        a = next(iterable)
    except StopIteration:
        return

    try:
        b = next(iterable)
    except StopIteration:
        yield (a, None)
        return

    yield (a, b)

    prev = b
    for item in iterable:
        yield (prev, item)
        prev = item

