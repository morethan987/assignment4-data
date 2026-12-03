import hashlib
import random
import re
import shutil
import string
import unicodedata
from collections import defaultdict
from functools import lru_cache
from hashlib import blake2b
from os import PathLike
from pathlib import Path

PUNCT_SET = set(string.punctuation)
MERSENNE_PRIME = (1 << 61) - 1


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


def normalize_text(text: str) -> list[str]:
    # compress into one line
    text = " ".join(text.split())
    # NFD norm: é -> e + \u0301
    text = unicodedata.normalize("NFD", text)
    # rm accents
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    # lower case
    text = text.lower()
    # rm punctuations
    text = "".join(ch for ch in text if not unicodedata.category(ch).startswith("P") and ch not in PUNCT_SET)
    # norm white spaces
    text = re.sub(r"\s+", " ", text).strip()
    return text.split()


def _hash_ngram_str(ngram_str: str) -> int:
    digest = hashlib.blake2b(ngram_str.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "little")


def minhash_deduplication(
    input_files: list[PathLike],
    num_hashes: int,
    num_bands: int,
    ngrams: int,
    jaccard_threshold: float,
    output_directory: PathLike,
) -> None:
    """Minhash deduplication.
    num_hashes % num_bands should equal 0.
    """
    assert num_hashes % num_bands == 0, "num_hashes must be divisible by num_bands"
    rows_per_band = num_hashes // num_bands

    output_dir = Path(output_directory)
    output_dir.mkdir(parents=True, exist_ok=True)

    # hash family: h_k(x) = (a_k * x + b_k) % p
    rng = random.Random(42)
    a_params = [rng.randint(1, MERSENNE_PRIME - 1) for _ in range(num_hashes)]
    b_params = [rng.randint(0, MERSENNE_PRIME - 1) for _ in range(num_hashes)]

    # get signatures
    signatures: dict[int, list[int]] = {}
    for idx, file in enumerate(input_files):
        with open(file, encoding="utf-8") as f:
            words = normalize_text(f.read())

        if len(words) < ngrams:
            continue

        sig = [MERSENNE_PRIME] * num_hashes
        for i in range(len(words) - ngrams + 1):
            x = _hash_ngram_str(" ".join(words[i : i + ngrams]))
            for k in range(num_hashes):
                h = (a_params[k] * x + b_params[k]) % MERSENNE_PRIME
                sig[k] = min(sig[k], h)

        signatures[idx] = sig

    # find candidate pairs
    candidate_pairs: set[tuple[int, int]] = set()
    for band_idx in range(num_bands):
        buckets: defaultdict[tuple[int, ...], list[int]] = defaultdict(list)
        start = band_idx * rows_per_band
        end = start + rows_per_band

        for doc_id, sig in signatures.items():
            buckets[tuple(sig[start:end])].append(doc_id)

        for doc_ids in buckets.values():
            if len(doc_ids) > 1:
                for i in range(len(doc_ids)):
                    for j in range(i + 1, len(doc_ids)):
                        u, v = doc_ids[i], doc_ids[j]
                        candidate_pairs.add((u, v) if u < v else (v, u))

    # read by candidate groups
    parent = list(range(len(input_files)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x: int, y: int) -> None:
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[ry] = rx

    @lru_cache(maxsize=256)
    def get_doc_ngrams(doc_id: int) -> set[str]:
        with open(input_files[doc_id], encoding="utf-8") as f:
            words = normalize_text(f.read())
        return {" ".join(words[i : i + ngrams]) for i in range(len(words) - ngrams + 1)}

    # iterate on sorted set to exploit lru cache
    for u, v in sorted(candidate_pairs):
        if find(u) == find(v):
            continue
        set_u = get_doc_ngrams(u)
        set_v = get_doc_ngrams(v)
        intersection = len(set_u & set_v)
        union_size = len(set_u) + len(set_v) - intersection
        jaccard = intersection / union_size if union_size > 0 else 0.0
        if jaccard >= jaccard_threshold:
            union(u, v)

    # group by cluster, randomly keep one
    clusters: defaultdict[int, list[int]] = defaultdict(list)
    for idx in range(len(input_files)):
        clusters[find(idx)].append(idx)
    retained_indices = [random.choice(docs) for docs in clusters.values()]

    # output
    for idx in retained_indices:
        src_path = Path(input_files[idx])
        dst_path = output_dir / src_path.name
        shutil.copyfile(src_path, dst_path)
