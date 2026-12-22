# Plan: a project account and a project email

Written 2026-12-23. For the two of us who run the live clone on the server
`esmporium`. When it is done, fold the result into the README ("Running it on the
server") and tick off item 1 of "Next" in [PLAN.md](../PLAN.md).

## Why

Right now the live clone is shared between our two personal accounts. The setup
works, but it has two limits:

- **Email**: the daily email goes out from one person's personal Gmail. Its app
  password is in `.env.secret`, which only that person can read, so the other can't
  run anything with `--send` (or `scripts/run-stages.sh`).
- **Stopping jobs**: Linux doesn't let one user stop another's processes, so neither
  of us can stop a search or download the other started. That includes the cron
  jobs, which run as whoever owns the crontab.

Both go away if everything runs as **one project account** that we can both become,
and the email goes out from **one project Gmail account** whose password that
project account holds.

## What it will look like

- A Linux account on the server, `esmproj` (see "Decisions" for the name). Nobody
  logs in as it directly and it has no password. Each of us logs in as ourselves and
  runs `sudo -iu esmproj`. We both already have sudo, so that works with no further
  setup, and every switch is logged.
- `esmproj` owns the live clone, the downloaded data, the crontab, the tmux sessions,
  and `.env.secret`. Whichever of us is `esmproj` at the time can start, watch, stop,
  `git pull` and send email, all the same way.
- A project Gmail account sends the daily email. Its app password is in the live
  clone's `.env.secret` (owned by `esmproj`, `chmod 600`). Its login details and
  backup codes are in a file in `esmproj`'s home, `chmod 600`. We can each read it
  with sudo, and it never goes into chat, email or the repo.
- Our personal accounts keep their development clones in `/data/<user>/`, as now.

## Decisions

1. **The account's name.** `esmproj` is used below. A longer name such as
   `esmporium-shared-project` works too (Debian allows up to 32 characters), but
   `ps`, `top` and `ls -l` cut user names longer than 8 characters to something like
   `esmporiu+`. That makes it harder to see at a glance whose jobs are whose, which
   is the point of this. It also shouldn't be just `esmporium`, because that is
   already the group and the server's name. If you pick a different name, replace
   `esmproj` everywhere below.
2. **The Gmail address**, e.g. `esmporium.scm.data@gmail.com`, if it's free. Written
   `<project gmail>` below.
3. **When to switch.** Pick a time when the staged first search has finished (check
   with `make status`), not close to 18:00 UTC (the daily search), and when we're
   both around.

## Step 1: the project Gmail account (either of us, on a laptop)

1. Create the account at <https://accounts.google.com/signup>. Use a name that says
   what it is, e.g. "ESMporium SCM calibration data". The inbox shows this name.
2. Turn on **2-Step Verification** (Google account → Security). Google needs a phone
   for this. Add the other person's phone as a backup phone too, so the account
   doesn't depend on one person.
3. Make **backup codes** (same page), so either of us can get in without a phone.
4. Make an **app password** at <https://myaccount.google.com/apppasswords> and call
   it "esmporium server". Google shows it as four groups of four letters; the server
   needs the 16 letters without spaces.
5. **Forwarding** (Gmail → Settings → Forwarding): forward everything to both our
   work addresses. That way bounces, Google security alerts and anyone replying to
   the daily email reach a person. Each of us has to confirm the forwarding once.
6. Don't send the password, app password or backup codes to each other by chat or
   email. Write them straight into the file in Step 3 (or keep them in a password
   manager we both use).

The first send from the server may set off a Google "new sign-in" alert. Answer "yes,
it was me" (the alert is forwarded to us).

## Step 2: create the account (either of us, with sudo)

```sh
# Check /home has room for the uv cache (a few GB)
df -h /home

# The account: its main group is esmporium, so what it creates stays readable by
# the group (our dev clones read the live database and logs)
sudo useradd --create-home --shell /bin/bash --gid esmporium \
    --comment "ESMporium SCM calibration data (shared)" esmproj
sudo passwd -l esmproj          # no password: the only way in is sudo -iu

# If /etc/cron.allow exists, esmproj must be listed in it to have a crontab
[ -f /etc/cron.allow ] && echo esmproj | sudo tee -a /etc/cron.allow

# Check it works
sudo -iu esmproj whoami         # prints esmproj
```

The home folder stays in `/home/esmproj`, not under `/data/esmporium`. The default
ACLs there would make a home folder group-writable, which is wrong for one that
holds passwords.

## Step 3: set up the account (as esmproj)

```sh
sudo -iu esmproj

# uv, in ~/.local/bin (where the run-*.sh scripts look for it)
curl -LsSf https://astral.sh/uv/install.sh | sh

# The shared Python (the live clone's venv is built from it)
echo 'export UV_PYTHON_INSTALL_DIR=/data/esmporium/uv/python' >> ~/.bashrc

# The Gmail account's details, for us, not for the code
cat > ~/gmail-account.txt <<'EOF'
Address:        <project gmail>
Password:       ...
App password:   ... (name: "esmporium server", made YYYY-MM-DD)
Backup codes:   ...
2-step phones:  ...
EOF
chmod 600 ~/gmail-account.txt

exit
```

## Step 4: the switch (either of us, about 30 minutes)

Steps 1-3 change nothing that's running and can be done any time. This step moves
the running system over.

```sh
cd /data/esmporium/esmporium-scm-calibration-data

# 1. What's running, and as whom
make status
ps -eo user,pid,lstart,args | grep -E "scm-data|run-(search|download|stages)" | grep -v grep
tmux ls                         # and the other person checks theirs

# 2. Take the jobs out of the personal crontab: comment out both lines.
#    The other person checks that their crontab has none.
crontab -e
crontab -l

# 3. Stop the download worker (whoever owns it, or with sudo). Files that were
#    half-downloaded are fetched again. Let a search finish instead of stopping it,
#    if you can.
sudo pkill -f "scm-data download"

# 4. Give everything to esmproj. The group stays esmporium, and the setgid bits and
#    default ACLs stay, so the group can still read (and write) as now.
#    The data folder holds many files, so this takes a few minutes.
sudo chown -R esmproj:esmporium /data/esmporium
```

Then, as `esmproj`:

```sh
sudo -iu esmproj
cd /data/esmporium/esmporium-scm-calibration-data

# 5. The new email settings. In .env, change the sender and the user name:
#      EMAIL_SENDER="ESMporium SCM calibration data <project gmail>"
#      SMTP_USERNAME=<project gmail>
#    and replace .env.secret, which holds the app password only:
$EDITOR .env
printf 'SMTP_PASSWORD=%s\n' 'the16letters' > .env.secret   # or edit it with $EDITOR
chmod 640 .env
chmod 600 .env.secret
setfacl -b .env .env.secret     # .env and .env.secret stay out of the group's ACL

# 6. Check it works
git status                      # no "dubious ownership" complaint: esmproj owns it now
uv sync
make status
make test-email                 # check it arrives from the project address

# 7. The crontab (crontab -e). The server clock is UTC.
#      UV_PYTHON_INSTALL_DIR=/data/esmporium/uv/python
#      MAILTO=<project gmail>
#      0 18 * * * /data/esmporium/esmporium-scm-calibration-data/scripts/run-search.sh --all
#      5 * * * * /data/esmporium/esmporium-scm-calibration-data/scripts/run-download.sh
crontab -e

# 8. Start downloading again now instead of waiting for the next :05
tmux new -s download -d "scripts/run-download.sh"
```

Once the test email has arrived from the project address, the old personal Gmail
app password isn't needed. Its owner revokes it (Google account → Security → App
passwords).

**If something goes wrong** before the switch is finished: put the two cron lines
back in the personal crontab, run `sudo chown -R <you>:esmporium /data/esmporium`,
and put back the old `.env.secret`. Nothing else has changed.

## Step 5 (optional): cron's own failure mails

The server has no mail program, so cron's `MAILTO` doesn't send anything today. With
the project Gmail, `msmtp` can provide one:

```sh
sudo apt install msmtp msmtp-mta      # provides /usr/sbin/sendmail
sudo -iu esmproj
cat > ~/.msmtprc <<'EOF'
defaults
auth on
tls on
tls_trust_file /etc/ssl/certs/ca-certificates.crt
account gmail
host smtp.gmail.com
port 587
from <project gmail>
user <project gmail>
password the16letters
account default : gmail
EOF
chmod 600 ~/.msmtprc
printf 'Subject: esmporium cron mail test\n\nIt works.\n' | /usr/sbin/sendmail <project gmail>
```

After that, a cron job that fails or prints anything emails `MAILTO`, which
forwards to us.

## Day to day, afterwards

Everything on the live system is done as `esmproj`:

```sh
sudo -iu esmproj
cd /data/esmporium/esmporium-scm-calibration-data
```

| To | Do |
| --- | --- |
| update the code | `git pull` (then `uv sync` if `uv.lock` changed) |
| see progress | `make status`, `uv run scm-data watch-search`, `uv run scm-data watch-downloads` |
| start a download worker | `tmux new -s download -d "scripts/run-download.sh"` |
| run a search that emails | `tmux new -s search -d "scripts/run-search.sh --all"` |
| restart the staged search | `tmux new -s stages -d "FROM_STAGE=N scripts/run-stages.sh --all"` |
| see what's running | `tmux ls`, `ps -u esmproj -o pid,lstart,args` |
| stop a job | `tmux kill-session -t download` (or `pkill -u esmproj -f "scm-data download"`) |
| change the schedule | `crontab -e` |
| leave | `exit` (jobs keep running) |

Because we're both the same user, we see the same tmux sessions and can stop each
other's jobs. That also means checking with each other before stopping something
the other started. If `tmux attach` complains about the terminal after `sudo -iu`,
run `script -q /dev/null` first and attach from inside that.

Watching from our personal accounts still works (the files are group-readable).
Don't start searches or downloads from a personal account any more, or they will
run as that person again. The run lock still prevents two at once, but it brings
back the problem of not being able to stop each other's jobs.

## Tidying up, once it has run for a day or two

- Daily email arrives from the project address; `make status` shows downloads
  counting up under `esmproj`.
- Delete the old clone `/data/azehrung/esmporium-scm-calibration-data` and its
  `old-before-move.sqlite` (PLAN.md, "Next" item 2).
- Update the README: the setup now uses the project account, and "Sharing the live
  clone" becomes "everyone is `esmproj`". The `UV_PYTHON_INSTALL_DIR` and
  `safe.directory` steps in our personal `~/.bashrc` and git config are then only
  needed for development clones that use the shared Python, or not at all.
- Remove `~/.scm-mail` from personal accounts if either of us made one.
