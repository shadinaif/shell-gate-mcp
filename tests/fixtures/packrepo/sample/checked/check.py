"""Refuse a protected name, which the argument schema cannot rule out."""
import json
import sys

from _helpers.names import is_protected


def main():
    """Accept the arguments unless the name is protected."""
    args = json.load(sys.stdin)
    if is_protected(args['name']):
        print(f"name '{args['name']}' is protected", file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
