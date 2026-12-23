# Test report — local-only revision

- Python unittest: **23/23 PASS**. Geometry: 6. State/data: 10. HTTP integration: 7. HTTP tests run two servers using synthetic arrays and simulated JPEG bytes, including no-login backend and calibration, internal AI auth, denial of nonlocal Host/cross-origin requests.
- Python compileall, JavaScript syntax and bash -n start.sh: PASS.
- Docker configuration statically inspected: two services, USB only in AI, backend port explicitly mapped to loopback, no user token files mounted. Not a real Compose validation/build.
- Browser automation attempted for the preceding revision but Chromium executable was unavailable; automatic connection and controls not verified in a real browser.
- Docker daemon, USB camera and actual model unavailable in workspace; no live inference, fps, physical accuracy or host network isolation verified.

Acceptance: start the local server on Linux with approved weights, verify loopback-only port and view without login, test USB unplug/reconnect, run calibration on measured floor and verify 9 independent points, test no-person clearing and capture a 10-minute CSI session. SSH tunnel access only through authorized accounts.
