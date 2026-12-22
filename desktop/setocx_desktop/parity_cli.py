"""Run the live/backtest parity check with the keys from Windows Credential Manager:  python -m
setocx_desktop.parity_cli SYMBOL START END"""

import sys
from . import keystore
from tradebot import parity

if __name__ == "__main__":
    keystore.apply_to_engine()
    sys.exit(parity.main(sys.argv[1:]))
