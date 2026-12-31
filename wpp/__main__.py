import sys

# 確かめているのは 3.12 以上。古い版では、ほかの読み込みの失敗より先にここで止める。
if sys.version_info < (3, 12):
    sys.exit("wpp には Python 3.12 以上が必要")

from wpp.cli import main  # noqa: E402

raise SystemExit(main())
