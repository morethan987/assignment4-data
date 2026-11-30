import bz2
import gzip
import random
import re
import urllib.request
from pathlib import Path

from cs336_data.common import get_shared_assets_path

opener = urllib.request.build_opener()
opener.addheaders = [("User-Agent", "cs336-assignment4-study/1.0 (local educational use)")]
urllib.request.install_opener(opener)

DUMP_DATE = "20260501"
NUM_SHARDS = 1  # download only one shard

base_url = f"https://dumps.wikimedia.org/enwiki/{DUMP_DATE}/"
html = urllib.request.urlopen(base_url).read().decode()
shards = sorted(set(re.findall(rf"enwiki-{DUMP_DATE}-pages-articles-multistream[0-9]+\.xml-p[0-9]+p[0-9]+\.bz2", html)))
print(f"{len(shards)} shards found, only download {NUM_SHARDS}: {shards[:NUM_SHARDS]}")

url_re = re.compile(
    r"\b(?:https?|telnet|gopher|file|wais|ftp):[\w/#~:.?+=&%@!\-.:?\\-]+?(?=[.:?\-]*(?:[^\w/#~:.?+=&%@!\-.:?\-]|$))"
)

root_path = get_shared_assets_path()
wiki_out = root_path / f"wiki/enwiki-{DUMP_DATE}-extracted_urls.txt.gz"
wiki_out.parent.mkdir(parents=True, exist_ok=True)

tmp_dir = Path("/tmp/wiki")
tmp_dir.mkdir(parents=True, exist_ok=True)

all_urls = []
for shard in shards[:NUM_SHARDS]:
    dump = tmp_dir / shard
    print(f"[wiki] downloading {shard} ...")
    urllib.request.urlretrieve(f"{base_url}{shard}", dump)
    with bz2.open(dump, "rt", errors="ignore") as f:
        for line in f:
            if refs := re.search("&lt;ref&gt(.*)&lt;/ref&gt;", line):
                all_urls.extend(url_re.findall(refs.group(0)))
    dump.unlink(missing_ok=True)

http_urls = [u for u in all_urls if u.startswith(("http://", "https://"))]
with gzip.open(wiki_out, "wt", encoding="utf-8") as f:
    for u in http_urls:
        f.write(u + "\n")
print(f"[wiki] Done! Total {len(http_urls)} URLs, written into {wiki_out}")

# subsample
sampled = random.sample(list(set(http_urls)), min(10_000, len(set(http_urls))))
sample_path = root_path / "wiki/subsampled_positive_urls.txt"
with open(sample_path, "w", encoding="utf-8") as f:
    for u in sampled:
        f.write(u + "\n")
print(f"Randomly sample {len(sampled)} pieces and write into {sample_path}")
