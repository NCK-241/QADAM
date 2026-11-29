import argparse
import socket
import threading
import time
import webbrowser
from urllib.error import URLError
from urllib.request import urlopen

import uvicorn


def open_when_ready(url):
    for _ in range(100):
        try:
            with urlopen(f"{url}/health", timeout=0.5) as response:
                if response.status == 200:
                    webbrowser.open(url)
                    return
        except (OSError, URLError):
            time.sleep(0.15)


def main():
    parser = argparse.ArgumentParser(description="Start QADAM Sport locally")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--port", type=int, default=8114)
    args = parser.parse_args()
    with socket.socket() as listener:
        try:
            listener.bind(("127.0.0.1", args.port))
        except OSError:
            listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        print(f"QADAM Sport: {url}", flush=True)
        if not args.no_browser:
            threading.Thread(target=open_when_ready, args=(url,), daemon=True).start()
        config = uvicorn.Config("main:app", host="127.0.0.1", port=port)
        uvicorn.Server(config).run(sockets=[listener])


if __name__ == "__main__":
    main()
