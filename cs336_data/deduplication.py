from collections import defaultdict
from hashlib import blake2b
from os import PathLike
from pathlib import Path


def exact_deduplication(input_files: list[PathLike], output_directory: PathLike) -> None:
    output_dir = Path(output_directory)
    output_dir.mkdir(parents=True, exist_ok=True)

    counter: defaultdict[bytes, int] = defaultdict(int)
    for file in input_files:
        with open(file, "rb") as f:
            for line in f:
                h = blake2b(line, digest_size=16).digest()
                counter[h] += 1

    for file in input_files:
        in_path = Path(file)
        out_path = output_dir / in_path.name
        with open(in_path, "rb") as fin, open(out_path, "wb") as fout:
            for line in fin:
                h = blake2b(line, digest_size=16).digest()
                if counter[h] == 1:
                    fout.write(line)


def minhash_deduplication(
    input_files: list[PathLike],
    num_hashes: int,
    num_bands: int,
    ngrams: int,
    jaccard_threshold: float,
    output_directory: PathLike,
) -> None:
    pass
