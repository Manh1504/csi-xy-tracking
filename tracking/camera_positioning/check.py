"""Check the local backend; no login required."""
import argparse
import json
from urllib.request import Request,urlopen
from urllib.error import URLError,HTTPError

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--base-url",default="http://127.0.0.1:28766")
    a=p.parse_args()
    try:
        for endpoint in ("/health","/combined","/data?after_id=0&limit=5"):
            req=Request(a.base_url.rstrip("/")+endpoint)
            with urlopen(req,timeout=5) as r:
                data=json.load(r)
                if data.pop("image_jpeg",None):
                    data["image_jpeg"]="[available]"
                print(endpoint,r.status,json.dumps(data,indent=2,ensure_ascii=False))
    except HTTPError as e:
        print("HTTP",e.code,e.read().decode(errors="replace"));raise SystemExit(1)
    except URLError as e:
        print("Connection failed:",e.reason);raise SystemExit(1)

if __name__=="__main__":
    main()
