"""The corpus builder must never remove or write into its source tree. Usage: python3 test_corpus.py"""
import tempfile
from pathlib import Path

import corpus


def rejected(src: Path, dst: Path) -> bool:
    try:
        corpus.build(corpus.cases()[0], src, dst)
    except ValueError:
        return True
    return False


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src, other = root / "base" / "src", root / "other"
        src.mkdir(parents=True)
        other.mkdir()
        (src / "f").write_text("x")
        (other / "keep").write_text("y")
        (root / "link").symlink_to(other)
        (root / "dangling").symlink_to(root / "nowhere")
        for dst in (src, src / "sub", src.parent, root / "link", root / "dangling"):
            assert rejected(src, dst), dst
        assert (src / "f").read_text() == "x" and (other / "keep").read_text() == "y"
        assert not rejected(src, root / "copy") and (root / "copy" / "f").read_text() == "x"
    print("OK")


if __name__ == "__main__":
    main()
