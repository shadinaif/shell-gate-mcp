"""Refuse protected words."""
import json
import os
import sys

from _helpers.words import is_protected


def main():
    args = json.load(sys.stdin)
    if is_protected(args['word'], os.environ.get('SAMPLE_PROTECTED', '')):
        print(f"word '{args['word']}' is protected", file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
