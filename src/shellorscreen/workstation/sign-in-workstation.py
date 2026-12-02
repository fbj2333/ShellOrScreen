"""Open the seeded account in the workstation browser during installation."""
import json
import sys
import time
from pathlib import Path
from urllib.error import URLError

import cdp

account = json.loads(Path(sys.argv[1]).read_text())
form = """(() => {
    const login = document.querySelector('form input[name=user_name]');
    const password = document.querySelector('form input[name=password]');
    if (!login || !password) return false;
    login.value = %s;
    password.value = %s;
    const remember = login.form.querySelector('input[name=remember]');
    if (remember) remember.checked = true;
    login.form.requestSubmit();
    return true;
})()""" % (json.dumps(account['name']), json.dumps(account['password']))
submitted = False
deadline = time.monotonic() + 150
while time.monotonic() < deadline:
    try:
        target = cdp.find_target(cdp.targets(0, port_base=9222),
                                 target_type='page', url_contains='localhost:3000/')
        if target and 'Dashboard' in target['title']:
            break
        if target and not submitted:
            submitted = cdp.evaluate(0, target, form, port_base=9222)
    except (OSError, URLError, RuntimeError):
        pass
    time.sleep(1)
else:
    raise RuntimeError('The seeded account did not reach its Gitea dashboard')

# Ask the browser to exit normally so the profile reaches disk before reboot.
cdp.call(0, target, 'Browser.close', port_base=9222)
