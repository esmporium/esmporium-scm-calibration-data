# Plan: a project account and a project email

Written 2026-12-23. For the two of us who run the live clone on the server
`esmporium`. When it is done, fold the result into the README ("Running it on the
server") and tick off item 1 of "Next" in [PLAN.md](../PLAN.md).

## Status (2026-12-23, 01:05 UTC)

Done: Steps 1-5. Since 01:02 UTC everything runs as `esmporiumprod`: the staged
search (restarted from stage 6, run 18), the download worker, and the crontab (no
personal crontab runs anything). Email goes out from `esmporium.prod@gmail.com`.

**For the second person**, once:

1. Check you can get in: `sudo -iu esmporiumprod` from your own account on the
   server (works now, as you have sudo). Then `exit`.
2. Your own SSH keys, so you can also `ssh prod` from your server account and
   `ssh esmporiumprod` from your laptop: Steps 3a and 3b, with your user name in
   the key labels (`-C`).
3. From now on, run nothing on the live system from your personal account. Use
   `esmporiumprod`; see "Day to day, afterwards".
4. The Gmail login details and backup codes are in `~/gmail-account.txt` in
   `esmporiumprod`'s home. Add your phone as a backup 2-step phone if it isn't
   yet.

Still to do: Step 6 (optional), the login greeting (Step 4), and "Tidying up".

## Why

Right now the live clone is shared between our two personal accounts. The setup
works, but it has two limits:

- **Email**: the daily email goes out from one person's personal Gmail. Its app
  password is in `.env.secret`, which only that person can read, so the other can't
  run anything with `--send` (or `scripts/run-stages.sh`).
- **Stopping jobs**: Linux doesn't let one user stop another's processes, so neither
  of us can stop a search or download the other started. That includes the cron
  jobs, which run as whoever owns the crontab.

Both go away if everything runs as **one project account** that we can both use,
and the email goes out from **one project Gmail account** whose password that
project account holds.

## What it will look like

- A Linux account on the server, **`esmporiumprod`**, which owns the live clone, the
  downloaded data, the crontab, the tmux sessions and `.env.secret`. Whichever of us
  is using it can start, watch, stop, `git pull` and send email, all the same way.
- Two ways in, both without a shared password:
  - **ssh**, from a laptop or from our own accounts on the server, each with our
    **own SSH key**. Each key is one line in the account's `authorized_keys`, so
    taking one person's access away doesn't affect the other's, and the server's
    log records whose key logged in.
  - **`sudo -iu esmporiumprod`**, from our own accounts on the server (we both have
    sudo).
- The account has no password at all. The server accepts only keys anyway
  (`PasswordAuthentication no`).
- A project Gmail account, **`esmporium.prod@gmail.com`**,
  sends the daily email. Its app password is in the live clone's `.env.secret`
  (owned by `esmporiumprod`, `chmod 600`). Its login details and backup codes are in
  a file in the account's home, `chmod 600`. They never go into chat, email or the
  repo.
- Our personal accounts keep their development clones in `/data/<user>/`, as now.

`ps`, `top` and `ls -l` shorten user names longer than 8 characters, so
`esmporiumprod` shows up as `esmpori+` there. The commands below ask `ps` for a wider
column (`user:16`).

## Order of work

| Step | What | Affects what's running? |
| --- | --- | --- |
| 1 | Project Gmail account | no |
| 2 | Create `esmporiumprod` | no |
| 3 | SSH keys: from our server accounts and from our laptops | no |
| 4 | Set up the account (uv, Gmail details file, login greeting) | no |
| 5 | **The switch**: hand the live clone, data and crontab to `esmporiumprod` | yes: wait for the staged search to finish, and stay away from 18:00 UTC |
| 6 | Optional: cron's own failure mails | no |

Steps 1-4 can be done any time. Step 5 waits until the staged first search has
finished (`make status`; on 2026-12-23 it was at stage 6 of 8).

## Step 1: the project Gmail account (either of us, on a laptop)

1. Create the account at <https://accounts.google.com/signup>:
   `esmporium.prod@gmail.com` (done 2026-12-23). Give it a name that says what it
   is, e.g. "ESMporium SCM calibration data". The inbox shows this name.
2. Turn on **2-Step Verification** (Google account → Security). Google needs a phone
   for this. Add the other person's phone as a backup phone too, so the account
   doesn't depend on one person.
3. Make **backup codes** (same page), so either of us can get in without a phone.
4. Make an **app password** at <https://myaccount.google.com/apppasswords> and call
   it "esmporium server". Google shows it as four groups of four letters; the server
   needs the 16 letters without spaces.
5. **Forwarding** (Gmail → Settings → Forwarding and POP/IMAP): forward everything
   to both our work addresses. That way bounces, Google security alerts and anyone
   replying to the daily email reach a person. Each of us has to confirm the
   forwarding once.
6. Don't send the password, app password or backup codes to each other by chat or
   email. Write them straight into the file in Step 4.

The first send from the server may set off a Google "new sign-in" alert. Answer
"yes, it was me" (the alert is forwarded to us).

## Step 2: create the account (on the server, either of us, with sudo)

```sh
ssh esmporium                   # as yourself, as now

sudo useradd --create-home --shell /bin/bash --gid esmporium \
    --comment "ESMporium SCM calibration data (shared)" esmporiumprod

# No password, but not "locked" either: '*' means no password can ever match, while
# ssh keys and sudo -iu still work. (A locked account, `passwd -l`, can stop ssh
# keys working on some setups.)
sudo usermod -p '*' esmporiumprod

# Check
getent passwd esmporiumprod     # esmporiumprod:x:...:/home/esmporiumprod:/bin/bash
id esmporiumprod                # its group is esmporium
sudo -iu esmporiumprod whoami   # esmporiumprod
```

Its main group is `esmporium`, so what it creates stays readable by the group (our
development clones read the live database and logs). Its home folder is
`/home/esmporiumprod`, not under `/data/esmporium`: the default ACLs there would make
a home folder group-writable, which is wrong for one that holds passwords, and ssh
refuses keys in a group-writable home anyway. `/home` has about 24 GB free, plenty
for the uv cache.

Then set up its ssh folder:

```sh
sudo -iu esmporiumprod bash -c '
    mkdir -p ~/.ssh && chmod 700 ~/.ssh
    touch ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys
    ls -la ~/.ssh'
```

## Step 3: SSH keys

Each of us does 3a and 3b for ourselves. Each key gets a comment saying whose it is
and where it lives (`-C`): it shows up in `authorized_keys` and in the logs.

When `ssh-keygen` asks for a passphrase, a passphrase is safer (macOS remembers it in
the keychain with the `UseKeychain` line below). Leaving it empty also works.

### 3a. From your own account on the server

```sh
# On the server, as yourself
ssh-keygen -t ed25519 -f ~/.ssh/esmporiumprod -C "<you>@esmporium server -> esmporiumprod"

# Add the public half to the account's authorized_keys
sudo tee -a /home/esmporiumprod/.ssh/authorized_keys < ~/.ssh/esmporiumprod.pub > /dev/null

# A short name for it: `ssh prod`
cat >> ~/.ssh/config <<'EOF'

Host prod
    HostName localhost
    User esmporiumprod
    IdentityFile ~/.ssh/esmporiumprod
    IdentitiesOnly yes
EOF
chmod 600 ~/.ssh/config

ssh prod                        # first time: answer "yes" to the host key question
whoami                          # esmporiumprod
exit
```

### 3b. From your laptop

On the laptop (macOS Terminal):

```sh
ssh-keygen -t ed25519 -f ~/.ssh/esmporiumprod -C "<you> laptop -> esmporiumprod"

# Copy the public half to the server (as yourself, the login that already works)
scp ~/.ssh/esmporiumprod.pub esmporium:/tmp/<you>-laptop.pub
```

On the server, as yourself:

```sh
sudo tee -a /home/esmporiumprod/.ssh/authorized_keys < /tmp/<you>-laptop.pub > /dev/null
rm /tmp/<you>-laptop.pub
```

Back on the laptop, add to `~/.ssh/config` (same address as your existing
`esmporium` entry; only the user and key differ):

```
Host esmporiumprod
    HostName 172.26.130.150
    User esmporiumprod
    IdentityFile ~/.ssh/esmporiumprod
    IdentitiesOnly yes
    UseKeychain yes
    AddKeysToAgent yes
```

```sh
ssh esmporiumprod               # straight into the shared account
whoami                          # esmporiumprod
exit
```

Your own login (`ssh esmporium`) is unchanged.

### 3c. Check the keys

On the server:

```sh
sudo ssh-keygen -lf /home/esmporiumprod/.ssh/authorized_keys
```

This lists each key's fingerprint and comment: one line per person per place (so
four lines once we've both done 3a and 3b).

### Taking a key away

Delete that line from `/home/esmporiumprod/.ssh/authorized_keys`
(`sudo -iu esmporiumprod nano ~/.ssh/authorized_keys`). Someone who leaves should
also come out of the group `esmporium` and lose sudo, or they can still get in with
`sudo -iu`.

## Step 4: set up the account (as esmporiumprod)

```sh
ssh prod                        # or: sudo -iu esmporiumprod

# uv, in ~/.local/bin (where the run-*.sh scripts look for it)
curl -LsSf https://astral.sh/uv/install.sh | sh

# The shared Python (the live clone's venv is built from it)
echo 'export UV_PYTHON_INSTALL_DIR=/data/esmporium/uv/python' >> ~/.bashrc

# The live clone, straight away on login
echo 'cd /data/esmporium/esmporium-scm-calibration-data 2> /dev/null' >> ~/.bashrc

# The Gmail account's details, for us, not for the code
touch ~/gmail-account.txt && chmod 600 ~/gmail-account.txt
nano ~/gmail-account.txt
#   Address:        esmporium.prod@gmail.com
#   Password:       ...
#   App password:   ... (name "esmporium server", made YYYY-MM-DD)
#   Backup codes:   ...
#   2-step phones:  ...
```

Then add the login greeting from "Who is in the shared account?", below, to
`~/.bashrc`. Log out and back in to check that it works.

## Step 5: the switch (either of us, about 30 minutes)

Do this only when `make status` shows the staged first search has finished, not
between about 17:30 and 18:30 UTC (the daily search starts at 18:00 UTC), and when
the other person knows it's happening.

As **the person whose crontab and jobs these are now**:

```sh
ssh esmporium
cd /data/esmporium/esmporium-scm-calibration-data

# 1. Nothing but the download worker should be running
make status
ps -eo user:16,pid,lstart,args | grep -E "scm-data|run-(search|download|stages)" | grep -v grep
tmux ls

# 2. Take the jobs out of your personal crontab: delete or comment out the
#    MAILTO, UV_PYTHON_INSTALL_DIR and two job lines. Keep a copy first.
crontab -l > ~/crontab-before-esmporiumprod.txt
crontab -e
crontab -l                      # nothing left that runs scm-data

# 3. Stop the download worker. Files that were half-downloaded are fetched again.
tmux kill-session -t download 2> /dev/null
pkill -f "scm-data download"
sleep 5; pgrep -af "scm-data" || echo "nothing running"

# 4. Hand the live clone, the shared Python and the data to esmporiumprod. The group
#    stays esmporium, and the setgid bits and default ACLs stay, so the group can
#    still read (and write) as now. data/ holds many files: a few minutes.
sudo chown -R esmporiumprod:esmporium \
    /data/esmporium/esmporium-scm-calibration-data \
    /data/esmporium/uv \
    /data/esmporium/data
```

(The other folders in `/data/esmporium`, `repo`, `zeb` and `dbs`, aren't part of the
live system and stay as they are.)

Then **as esmporiumprod**:

```sh
ssh prod                        # or: sudo -iu esmporiumprod
cd /data/esmporium/esmporium-scm-calibration-data

# 5. The new email settings. In .env, change these two lines:
#      EMAIL_SENDER="ESMporium SCM calibration data <esmporium.prod@gmail.com>"
#      SMTP_USERNAME=esmporium.prod@gmail.com
nano .env
#    .env.secret holds just the app password. Replace the old one:
nano .env.secret                # SMTP_PASSWORD=<the 16 letters, no spaces>
chmod 640 .env
chmod 600 .env.secret
setfacl -b .env .env.secret     # keep both out of the group's default ACL
ls -l .env .env.secret          # -rw-r----- and -rw-------, both esmporiumprod

# 6. Check it works
git status                      # no "dubious ownership" complaint
git pull
uv sync
make status
make test-email                 # check it arrives, from esmporium.prod@gmail.com

# 7. The crontab (crontab -e). The server's clock is UTC.
crontab -e
#      UV_PYTHON_INSTALL_DIR=/data/esmporium/uv/python
#      MAILTO=esmporium.prod@gmail.com
#      0 18 * * * /data/esmporium/esmporium-scm-calibration-data/scripts/run-search.sh --all
#      5 * * * * /data/esmporium/esmporium-scm-calibration-data/scripts/run-download.sh
crontab -l

# 8. Start downloading again now, instead of waiting for the next :05
tmux new -s download -d "scripts/run-download.sh"
tmux ls
uv run scm-data watch-downloads # Ctrl+C to leave; the worker carries on
```

Once the test email has arrived from the project address, the old personal Gmail
app password isn't needed. Its owner revokes it (Google account → Security → App
passwords).

**If something goes wrong**, before the switch is finished: put your crontab back
(`crontab ~/crontab-before-esmporiumprod.txt`), run
`sudo chown -R <you>:esmporium` on the same three folders, and put back the old
`.env.secret`. Nothing else has changed.

## Step 6 (optional): cron's own failure mails

The server has no mail program, so cron's `MAILTO` doesn't send anything today. With
the project Gmail, `msmtp` can provide one:

```sh
sudo apt install msmtp msmtp-mta      # provides /usr/sbin/sendmail
                                      # (say no if asked about AppArmor)
ssh prod
touch ~/.msmtprc && chmod 600 ~/.msmtprc
nano ~/.msmtprc
#   defaults
#   auth on
#   tls on
#   tls_trust_file /etc/ssl/certs/ca-certificates.crt
#   account gmail
#   host smtp.gmail.com
#   port 587
#   from esmporium.prod@gmail.com
#   user esmporium.prod@gmail.com
#   password <the 16 letters>
#   account default : gmail
printf 'Subject: esmporium cron mail test\n\nIt works.\n' | /usr/sbin/sendmail esmporium.prod@gmail.com
```

After that, a cron job that fails or prints anything emails `MAILTO`, which forwards
to us.

## Who is in the shared account?

Because we're both the same user, the system can't tell us apart by name. These
show who is there and how they got in.

| Question | Command | Notes |
| --- | --- | --- |
| Who's logged in over ssh right now? | `who` or `w` | Lines for `esmporiumprod`, with where they came from: `127.0.0.1`/`::1` is `ssh prod` from someone's server account, anything else is a laptop. `sudo -iu` sessions **don't** show up here. |
| Every shell and job running as the account | `ps -u esmporiumprod -o user:16,pid,tty,lstart,args --forest` | Catches everything, `sudo -iu` shells included. Each `pts/N` is one terminal. |
| Whose key opened each ssh session? | `sudo journalctl -u ssh --since today \| grep "publickey for esmporiumprod"` | Gives a key fingerprint (`SHA256:...`). Match it against `sudo ssh-keygen -lf /home/esmporiumprod/.ssh/authorized_keys`, whose comment says whose key it is. |
| Who used `sudo -iu`? | `sudo journalctl _COMM=sudo --since today \| grep esmporiumprod` | Each line names the person, e.g. `<you> : TTY=pts/1 ; ... ; USER=esmporiumprod`. |
| Past ssh logins | `last esmporiumprod` | When, how long, and from where. |
| What's running in tmux? | `tmux ls` (as esmporiumprod) | We share tmux sessions now. |

**Login greeting.** Add this to esmporiumprod's `~/.bashrc` (Step 4), so every login
says who else is already there:

```sh
# Tell whoever logs in what else is going on in this account
if [[ $- == *i* ]]; then
    echo "--- esmporiumprod: other terminals open as this account ---"
    ps -u esmporiumprod -o pid=,tty=,lstart=,args= \
        | awk -v me="$(ps -o tty= -p $$ | tr -d ' ')" '$2 ~ /^pts/ && $2 != me && $NF ~ /bash$/'
    echo "--- ssh logins ---"
    who | grep '^esmporiumprod ' || echo "(none besides this one)"
    echo "--- tmux sessions ---"
    tmux ls 2> /dev/null || echo "(none)"
fi
```

## Day to day, afterwards

Everything on the live system is done as `esmporiumprod`:

```sh
ssh esmporiumprod               # from a laptop
ssh prod                        # from your own account on the server
sudo -iu esmporiumprod          # also from your own account on the server
```

Each of these lands in the live clone (from the `cd` in `~/.bashrc`).

| To | Do |
| --- | --- |
| update the code | `git pull` (then `uv sync` if `uv.lock` changed) |
| see progress | `make status`, `uv run scm-data watch-search`, `uv run scm-data watch-downloads` |
| start a download worker | `tmux new -s download -d "scripts/run-download.sh"` |
| run a search that emails | `tmux new -s search -d "scripts/run-search.sh --all"` |
| restart the staged search | `tmux new -s stages -d "FROM_STAGE=N scripts/run-stages.sh --all"` |
| see what's running | `tmux ls`, `ps -u esmporiumprod -o user:16,pid,lstart,args` |
| stop a job | `tmux kill-session -t download` (or `pkill -u esmporiumprod -f "scm-data download"`) |
| change the schedule | `crontab -e` |
| leave | `exit` (jobs keep running) |

Because we're both the same user, we see the same tmux sessions and can stop each
other's jobs. That also means checking with each other (or the greeting) before
stopping something the other started. If `tmux attach` complains about the terminal
after `sudo -iu`, use `ssh prod` instead.

Watching from our personal accounts still works (the files are group-readable).
Don't start searches or downloads from a personal account any more, or they will run
as that person again. The run lock still prevents two at once, but it brings back
the problem of not being able to stop each other's jobs.

## Tidying up, once it has run for a day or two

- Daily email arrives from the project address; `make status` shows downloads
  counting up, and `ps` shows them running as `esmporiumprod`.
- Delete the old clone `/data/azehrung/esmporium-scm-calibration-data` and its
  `old-before-move.sqlite` (PLAN.md, "Next" item 2).
- Update the README: the setup now uses the project account, and "Sharing the live
  clone" becomes "everyone is `esmporiumprod`". The `UV_PYTHON_INSTALL_DIR` and
  `safe.directory` lines in our personal `~/.bashrc` and git config are then only
  needed for development clones that use the shared Python, or not at all.
- Remove `~/.scm-mail` from personal accounts if either of us made one.
