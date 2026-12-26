"""Let a Kobo know when its store sign-in has expired. Run by prepare.sh.

The store then answers with status 401 and an empty page. Calibre-Web cannot read
that, and gives the Kobo its own list of store addresses as if all were well. The
Kobo never renews its sign-in, and that list has nothing for OverDrive.
"""

FILE = "/app/calibre-web-automated/cps/kobo.py"
BEFORE = """\
            store_response = make_request_to_kobo_store()
            store_response_json = store_response.json()
"""
AFTER = """\
            store_response = make_request_to_kobo_store()
            if store_response.status_code == 401 and not store_response.content:
                log.info("Kobo Store sign-in expired. Passing this on to the Kobo.")
                return make_proxy_response(store_response)
            store_response_json = store_response.json()
"""

with open(FILE) as file:
    code = file.read()
if AFTER not in code:
    if code.count(BEFORE) == 1:
        with open(FILE, "w") as file:
            file.write(code.replace(BEFORE, AFTER))
    else:
        print("Calibre-Web has changed, so the fix for expired Kobo sign-ins was left out.")
