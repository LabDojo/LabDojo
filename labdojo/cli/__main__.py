"""允许以 python3 -B -m labdojo.cli <argv...> 运行薄客户端。"""

import sys

from .client import main


if __name__ == "__main__":
    sys.exit(main())
