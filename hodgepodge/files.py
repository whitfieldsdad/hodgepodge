import dataclasses
import fnmatch
import glob
import gzip
import itertools
import json
import hodgepodge.strings
import os
import threading
from typing import Iterable, Iterator, List, Optional, Set, Tuple, Union
from dataclasses import dataclass
from hodgepodge.constants import FILE_EXTENSIONS_TO_FILE_TYPES, FILE_TYPES_TO_FILE_EXTENSIONS, GZIP, JSON, JSONL
from hodgepodge.hashing import DEFAULT_FILE_HASHING_BLOCK_SIZE, Hash
from hodgepodge import hashing, dataframes
import concurrent.futures
import contextlib

INCLUDE_HASHES = False
INCLUDE_SIZE = False

FOLLOW_SYMLINKS = False


@dataclass()
class File:
    path: str
    name: str
    directory: str
    size: Optional[int] = None
    hashes: List[Hash] = dataclasses.field(default_factory=list)


def get_file_metadata(path: str, include_size: bool = False, include_hashes: bool = False, hash_algorithms: Optional[Iterable[str]] = None, hashing_block_size: int = DEFAULT_FILE_HASHING_BLOCK_SIZE) -> File:
    file = File(
        path=path,
        name=os.path.basename(path),
        directory=os.path.dirname(path),
    )

    if include_size:
        file.size = os.path.getsize(path)
    
    if include_hashes:
        file.hashes = hashing.get_file_hashes(
            path=path,
            algorithms=hash_algorithms,
            block_size=hashing_block_size
        )
    
    return file


def iter_file_metadata(
        roots: Union[str, Iterable[str]], 
        filename_patterns: Optional[Iterable[str]] = None,
        follow_symlinks: bool = FOLLOW_SYMLINKS,
        include_size: bool = INCLUDE_SIZE,
        include_hashes: bool = INCLUDE_HASHES,
        hash_algorithms: Optional[Iterable[str]] = None) -> Iterator[File]:
    
    paths = iter_file_paths(
        roots=roots,
        include_files=True,
        include_directories=False,
        filename_patterns=filename_patterns,
        follow_symlinks=follow_symlinks,
    )

    shutdown_event = threading.Event()
    with concurrent.futures.ThreadPoolExecutor() as executor:
        futures = []
        for path in paths:
            if shutdown_event.is_set():
                break
    
            future = executor.submit(
                get_file_metadata, 
                path=path, 
                include_size=include_size,
                include_hashes=include_hashes, 
                hash_algorithms=hash_algorithms,
            )
            futures.append(future)
        
        for future in concurrent.futures.as_completed(futures):
            if shutdown_event.is_set():
                break

            yield future.result()


def iter_file_paths(
        roots: Union[str, Iterable[str]], 
        include_files: bool = True,
        include_directories: bool = False,
        filename_patterns: Optional[Iterable[str]] = None,
        excluded_filename_patterns: Optional[Iterable[str]] = None,
        follow_symlinks: bool = False) -> Iterator[str]:
    """
    Search for files and directories matching the provided criteria.

    Roots can be files, directories, or glob patterns (e.g. `~/data/2024-*`, `data/**/*.json`). Directories, including
    those matched by a glob pattern, are searched recursively.
    """
    if not (include_files or include_directories):
        raise ValueError('At least one of include_files or include_directories must be True')

    roots = [roots] if isinstance(roots, str) else roots
    roots = list(itertools.chain.from_iterable(expand_glob(root) for root in roots))

    if len(roots) > 1:
        roots = get_non_overlapping_paths(roots)

    for root in roots:
        for path in _iter_file_paths(
            root=root,
            follow_symlinks=follow_symlinks,
            include_files=include_files,
            include_directories=include_directories,
        ):
            if filename_patterns or excluded_filename_patterns:
                filename = os.path.basename(path)
                if filename_patterns and not any(fnmatch.fnmatch(filename, pattern) for pattern in filename_patterns):
                    continue
            
                if excluded_filename_patterns and any(fnmatch.fnmatch(filename, pattern) for pattern in excluded_filename_patterns):
                    continue
            
            yield path


def _iter_file_paths(
        root: str,
        follow_symlinks: bool = False,
        include_files: bool = True,
        include_directories: bool = False) -> Iterator[str]:

    if os.path.exists(root):
        if not os.path.isdir(root):
            yield root
        else:
            for directory, subdirectories, filenames in os.walk(root, followlinks=follow_symlinks):
                if include_directories:
                    for subdirectory in subdirectories:
                        yield os.path.join(directory, subdirectory)

                if include_files:
                    for filename in filenames:
                        yield os.path.join(directory, filename)
    


def read_documents_from_files(paths: Iterable[str]) -> Iterator[dict]:
    shutdown_event = threading.Event()
    with concurrent.futures.ThreadPoolExecutor() as executor:
        futures = []
        for path in paths:
            if shutdown_event.is_set():
                break
    
            future = executor.submit(read_documents_from_file, path)
            futures.append(future)
        
        for future in concurrent.futures.as_completed(futures):
            if shutdown_event.is_set():
                break

            yield from future.result()


def read_documents_from_file(path: str) -> Iterator[dict]:
    """
    Read documents from a file.

    JSON and JSONL files are parsed directly rather than through a dataframe: documents in these files may use different
    types for the same field (e.g. a string in one document and an object in another), which a dataframe column can't
    hold.
    """
    path = get_real_path(path)
    file_type, compression_type = get_file_and_compression_type_from_path(path)
    if file_type in (JSON, JSONL):
        yield from _read_documents_from_json_file(path, file_type, compression_type)
    else:
        df = dataframes.read_dataframe(path)
        yield from df.iter_rows(named=True)


def _read_documents_from_json_file(path: str, file_type: str, compression_type: Optional[str]) -> Iterator[dict]:
    opener = gzip.open if compression_type == GZIP else open
    with opener(path, 'rt', encoding='utf-8') as f:
        if file_type == JSONL:
            for line in f:
                if line.strip():
                    yield json.loads(line)
        else:
            data = json.load(f)
            if isinstance(data, list):
                yield from data
            else:
                yield data


def get_non_overlapping_paths(paths: Iterable[str]) -> Set[str]:
    """
    Returns a set of non-overlapping paths from the given iterable of paths.
    
    A path is considered overlapping if it is a subpath of another path in the set.
    """
    paths = sorted(set(paths))
    non_overlapping_paths = set()
    for path in paths:
        if not any(path_overlaps(path, other) for other in non_overlapping_paths):
            non_overlapping_paths.add(path)
    return non_overlapping_paths


def path_overlaps(a: str, b: str, resolve: bool = False) -> bool:
    """
    Checks if path `a` overlaps with path `b`. 
    
    Paths are considered to overlap if one is a subpath of the other. 
    
    For example:

    `/usr/local/bin` overlaps with `/usr/local` as they share a common prefix of `/usr/local`.
    """
    if resolve:
        a = get_real_path(a)
        b = get_real_path(b)

    a = os.path.join(a, '')
    b = os.path.join(b, '')
    return a.startswith(b) or b.startswith(a)


def get_real_path(path: str) -> str:
    """
    Get the real path of `path` by:

    - Expanding environment variables
    - Expanding user home directory
    - Resolving symbolic links
    """
    fs = [ 
        os.path.expandvars,
        os.path.expanduser,
        os.path.realpath,
    ]
    for f in fs:
        path = f(path)
    return path


def expand_glob(path: str) -> List[str]:
    """
    Get the real paths of the files and directories matching a path or glob pattern (e.g. `~/data/2024-*`).

    Environment variables and `~` are expanded, and `**` matches any number of nested directories.

    Paths that exist are never treated as patterns, so names containing glob characters (e.g. `data[1].json`) can be
    used as is.
    """
    path = os.path.expanduser(os.path.expandvars(path))
    if glob.has_magic(path) and not os.path.lexists(path):
        return sorted({os.path.realpath(match) for match in glob.iglob(path, recursive=True)})
    return [os.path.realpath(path)]


@contextlib.contextmanager
def replace_file_when_complete(path: str) -> Iterator[str]:
    """
    Yield a temporary path to write to, and move it to the provided path on success.

    This way, a file that exists is always complete, even if an earlier run was interrupted.
    """
    directory, filename = os.path.split(path)

    # Keep the file extension, since it can determine the output format (e.g. PNG or SVG)
    temp_path = os.path.join(directory, f'.tmp-{filename}')
    try:
        yield temp_path
        os.replace(temp_path, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.remove(temp_path)


def replace_file_extension(input_path: str, output_file_type: str, output_compression_type: Optional[str] = None) -> str:
    input_file_type, input_compression_type = get_file_and_compression_type_from_path(input_path)
    input_file_extension = FILE_TYPES_TO_FILE_EXTENSIONS[(input_file_type, input_compression_type)]
    output_file_extension = FILE_TYPES_TO_FILE_EXTENSIONS[(output_file_type, output_compression_type)]
    output_path = hodgepodge.strings.replace_suffix(input_path, input_file_extension, output_file_extension)
    return output_path


def get_file_and_compression_type_from_path(path: str) -> Tuple[Optional[str], Optional[str]]:
    filename = os.path.basename(path)
    for ext, (ftype, ctype) in FILE_EXTENSIONS_TO_FILE_TYPES.items():
        if filename.endswith(ext):
            return ftype, ctype
    else:
        raise ValueError(f"Could not infer file type and compression type from path: {path}")
