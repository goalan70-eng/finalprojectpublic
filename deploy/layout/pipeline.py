"""File I/O and content identifiers for the document layout worker."""
from hashlib import file_digest, sha256
import json


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def hash_file(path):
    with path.open("rb") as stream:
        return file_digest(stream,"sha256").hexdigest()


def write(path,value):
    tmp=path.with_suffix(path.suffix+".tmp")
    tmp.write_text(json.dumps(value,ensure_ascii=False,allow_nan=False,indent=2)+"\n",encoding="utf-8")
    tmp.replace(path)


def save_image(path,image):
    tmp=path.with_suffix(".tmp")
    image.save(tmp,format="PNG")
    tmp.replace(path)


def key_for(value):
    return sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()
