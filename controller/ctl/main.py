import argparse
import os

from .web import serve


def main():
    ap = argparse.ArgumentParser(description="DigiLive 商品问答控制器")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=int(os.environ.get("CTL_PORT", "8030")))
    args = ap.parse_args()
    serve(args.host, args.port)


if __name__ == "__main__":
    main()