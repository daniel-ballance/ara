# Serve the latest push to main

The Framework host runs one application service, `ara-web.service`, on loopback port 8000. Tailscale Serve proxies HTTPS to that port within the tailnet. A user timer checks `origin/main` about once a minute, including pushes made from other machines. No incoming webhook or GitHub runner is needed.

The [deployment script](deploy-main.sh) fetches the remote branch and builds a Git archive of its exact commit under `~/.local/share/ara-web/releases/`. It never checks out a branch or merges into your development tree. The service keeps its original working directory for project state. Each release has its own Python environment, dependencies and built web assets.

An unchanged commit leaves the process alone. A successful build switches `current` atomically and restarts the application. This briefly interrupts connections. A failed build leaves the running application in place. A failed health or web asset check switches back to the prior release. The next timer tick retries. The host trusts pushes to `main` to run as the service user. Verification should happen before the push.

## Check the running version

Run these commands in the development checkout. The two revisions should match after the timer and build complete.

```bash
git ls-remote origin refs/heads/main
curl -fsS http://127.0.0.1:8000/ | grep ara-revision
systemctl --user list-timers ara-web-deploy.timer
journalctl --user -u ara-web-deploy.service -n 30
```

Use the tailnet HTTPS URL in place of localhost to check the proxy. To deploy immediately, run `systemctl --user start ara-web-deploy.service`. To pause updates, run `systemctl --user disable --now ara-web-deploy.timer`. The application continues to serve the current release.

## Install on a similar host

Start from an existing working user service and a checkout in `~/Code/ara`. Adapt [the release override](release.conf) to preserve your server arguments and [the deployment unit](ara-web-deploy.service) to locate Node, pnpm, uv and git. The user manager needs noninteractive fetch access to origin. Enable user lingering if the timer should run while logged out.

```bash
units="$HOME/.config/systemd/user"
root="$HOME/.local/share/ara-web"
mkdir -p "$units" "$root"
test -L "$root/current" || ln -s "$PWD" "$root/current"
install -Dm755 scripts/deploy/deploy-main.sh "$HOME/.local/lib/ara-web/deploy-main.sh"
install -m644 scripts/deploy/ara-web-deploy.{service,timer} "$units"
install -Dm644 scripts/deploy/release.conf "$units/ara-web.service.d/release.conf"
systemctl --user daemon-reload
systemctl --user start ara-web-deploy.service
systemctl --user enable --now ara-web-deploy.timer
```

The host keeps its own copy of the deployment script and units to isolate them from local branch changes. Reinstall them after changing the deployment logic. Run `scripts/deploy/test-deploy.sh` to test deployment and recovery with a disposable remote and simulated services.
