try:
    from mnemonic import Mnemonic
except ModuleNotFoundError:
    print("Missing package: mnemonic")
    print("Fix: python3 -m pip install mnemonic")
    sys.exit(1)

try:
    import bip32utils
except ModuleNotFoundError:
    print("Missing package: bip32utils")
    print("Fix: python3 -m pip install bip32utils")
    sys.exit(1)
