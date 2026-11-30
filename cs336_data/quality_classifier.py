"""Train and evaluate a quality classifier
Usage:
uv run cs336_data/quality_classifier.py
uv run cs336_data/quality_classifier.py --eval-only
"""

import io
import random
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import lru_cache
from pathlib import Path

import fasttext
import requests
from fastwarc import ArchiveIterator, WarcRecordType
from warcio.statusandheaders import StatusAndHeaders
from warcio.warcwriter import WARCWriter

from cs336_data.quality_filters import gopher_filter
from cs336_data.utils import detect_lang, extract_text_from_html_bytes

_thread_local = threading.local()

POS_LABEL = "wiki"
NEG_LABEL = "cc"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; CS336-Study/1.0)"}


def _get_session() -> requests.Session:
    if not hasattr(_thread_local, "session"):
        _thread_local.session = requests.Session()
    return _thread_local.session


def load_urls(urls_path: Path, max_urls: int | None = None) -> list[str]:
    urls = []
    with open(urls_path, encoding="utf-8") as f:
        for line in f:
            u = line.strip()
            if not u:
                continue
            u = u.removesuffix("&amp")
            urls.append(u)
    if max_urls is not None:
        urls = urls[:max_urls]
    return urls


def download_warc(urls: list[str], file: Path, workers: int = 4) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = file.with_name(file.name + ".tmp")
    write_lock = threading.Lock()
    skip_headers = {"content-encoding", "transfer-encoding", "content-length"}

    def fetch_and_write(url: str, writer: WARCWriter) -> bool:
        try:
            resp = _get_session().get(url, headers=HEADERS, timeout=(3, 5))
        except (requests.exceptions.RequestException, ValueError):
            return False

        content_type = resp.headers.get("Content-Type", "")
        if resp.status_code != 200 or "text/html" not in content_type.lower():
            return False

        headers_list = [(k, v) for k, v in resp.headers.items() if k.lower() not in skip_headers]
        headers_list.append(("Content-Length", str(len(resp.content))))
        http_headers = StatusAndHeaders(
            f"{resp.status_code} {resp.reason or 'OK'}",
            headers_list,
            protocol="HTTP/1.1",
        )

        with write_lock:
            record = writer.create_warc_record(
                resp.url,
                "response",
                payload=io.BytesIO(resp.content),
                length=len(resp.content),
                http_headers=http_headers,
            )
            writer.write_record(record)
        return True

    ok_count = 0
    done_count = 0
    with open(tmp_file, "wb") as fh:
        writer = WARCWriter(fh, gzip=True)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(fetch_and_write, url, writer) for url in urls]
            for fut in as_completed(futures):
                done_count += 1
                if fut.result():
                    ok_count += 1
                if done_count % 100 == 0 or done_count == len(urls):
                    print(
                        f"[crawl] {done_count}/{len(urls)} (saved HTML: {ok_count})",
                        flush=True,
                    )

    tmp_file.replace(file)


def format_line(txt: str, label: str) -> str:
    clean_text = " ".join(txt.split())
    return f"__label__{label} {clean_text}\n"


def is_high_quality_en(txt: str) -> bool:
    lang, score = detect_lang(txt)
    if lang != "en" or score < 0.5:
        return False
    return gopher_filter(txt)


def extract_positive_samples(warc_path: Path) -> list[str]:
    samples: list[str] = []
    with open(warc_path, "rb") as f:
        for record in ArchiveIterator(f, record_types=WarcRecordType.response, parse_http=True):
            content_type = record.http_content_type or ""
            if "text/html" not in content_type.lower():
                continue
            raw_bytes = record.reader.read()
            txt = extract_text_from_html_bytes(raw_bytes)
            if not txt:
                continue
            if is_high_quality_en(txt):
                samples.append(format_line(txt, POS_LABEL))
    return samples


def extract_negative_samples(wet_path: Path, max_samples: int) -> list[str]:
    samples: list[str] = []
    with open(wet_path, "rb") as f:
        for record in ArchiveIterator(f, record_types=WarcRecordType.conversion):
            txt = record.reader.read().decode("utf-8", errors="ignore")
            if not txt.strip():
                continue
            # language filter only
            lang, score = detect_lang(txt)
            if lang != "en" or score < 0.5:
                continue
            samples.append(format_line(txt, NEG_LABEL))
            if len(samples) >= max_samples:
                break
    return samples


def prepare_txt_data(warc_path: Path, cc_wet_path: Path) -> tuple[Path, Path, Path]:
    folder = warc_path.parent
    train_path = folder / "train.txt"
    eval_path = folder / "eval.txt"
    test_path = folder / "test.txt"

    if all(p.is_file() for p in (train_path, eval_path, test_path)):
        print("[data] train/eval/test.txt exit, skip building txt data.")
        return train_path, eval_path, test_path

    pos_data = extract_positive_samples(warc_path)
    print(f"[data] extracting positive done: {len(pos_data)}")

    # balance label
    neg_data = extract_negative_samples(cc_wet_path, max_samples=len(pos_data))
    print(f"[data] extracting negative samples done: {len(neg_data)}")

    all_data = pos_data + neg_data
    random.seed(42)
    random.shuffle(all_data)

    n = len(all_data)
    n_train = int(n * 0.8)
    n_eval = int(n * 0.1)

    train_data = all_data[:n_train]
    eval_data = all_data[n_train : n_train + n_eval]
    test_data = all_data[n_train + n_eval :]

    for path, split in [(train_path, train_data), (eval_path, eval_data), (test_path, test_data)]:
        with open(path, "w", encoding="utf-8") as f:
            f.writelines(split)
        print(f"[data] write into {path.name}: {len(split)}")

    return train_path, eval_path, test_path


def train(train_path: Path, eval_path: Path, model_path: Path) -> fasttext.FastText._FastText:
    model = fasttext.train_supervised(
        input=str(train_path),
        lr=0.5,
        epoch=15,
        wordNgrams=2,
        dim=100,
    )
    n_eval, prec, rec = model.test(str(eval_path))
    print(f"[eval] samples={n_eval}, P@1={prec:.4f}, R@1={rec:.4f}")

    model_path.parent.mkdir(parents=True, exist_ok=True)
    model.save_model(str(model_path))
    print(f"[train] model is saved to {model_path}")
    return model


def eval_model(model_path: Path, test_path: Path) -> None:
    model = fasttext.load_model(str(model_path))
    n_test, prec, rec = model.test(str(test_path))
    print(f"[test] samples={n_test}, P@1={prec:.4f}, R@1={rec:.4f}")

    correct_by_label = {POS_LABEL: [0, 0], NEG_LABEL: [0, 0]}
    with open(test_path, encoding="utf-8") as f:
        for line in f:
            true_lbl, text = line.split(" ", 1)
            true_lbl = true_lbl.replace("__label__", "")
            pred_labels, _ = model.predict(text.strip())
            pred_lbl = pred_labels[0].replace("__label__", "")
            correct_by_label[true_lbl][1] += 1
            if pred_lbl == true_lbl:
                correct_by_label[true_lbl][0] += 1

    for lbl, (ok, total) in correct_by_label.items():
        acc = ok / total if total else 0.0
        print(f"[test] label={lbl}: {ok}/{total} ({acc:.2%})")


def main():
    only_eval = "--eval-only" in sys.argv

    url_file = Path("local-shared-data/wiki/subsampled_positive_urls.txt")
    warc_file = Path("local-shared-data/wiki/subsampled_positive_urls.warc.gz")
    cc_wet_file = Path("local-shared-data/CC/example.warc.wet.gz")
    model_file = Path("local-shared-data/classifiers/quality_classifier.bin")

    if only_eval:
        if not model_file.is_file():
            raise FileNotFoundError(f"model not found: {model_file}, please train first.")
        _, _, test_path = prepare_txt_data(warc_file, cc_wet_file)
        eval_model(model_file, test_path)
        return

    if not warc_file.is_file():
        urls = load_urls(url_file)
        download_warc(urls, warc_file)

    train_path, eval_path, test_path = prepare_txt_data(warc_file, cc_wet_file)
    train(train_path, eval_path, model_file)
    eval_model(model_file, test_path)


@lru_cache(maxsize=1)
def _load_quality_model():
    model_path = Path("local-shared-data/classifiers/quality_classifier.bin")
    return fasttext.load_model(str(model_path))


def classify_quality(text: str) -> tuple[str, float]:
    model = _load_quality_model()
    clean_text = " ".join(text.split())
    labels, probs = model.predict(clean_text)
    label = labels[0].replace("__label__", "")
    score = min(max(float(probs[0]), 0.0), 1.0)
    return label, score


if __name__ == "__main__":
    # import after capture_http
    import requests

    main()
