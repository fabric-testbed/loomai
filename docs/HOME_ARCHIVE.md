# Home Volume Archive

Archives user home PVCs that have been idle for a year to Google Cloud Storage
(Archive class) and deletes the PVC. When the user comes back, the hub restores
the volume from the archive before their server starts. This is the LoomAI hub's
copy; the code lives in `archiver/` and ships as one image,
`kthare10/loomai-home-archiver`. (The FABRIC JupyterHub has its own copy in
fabric-testbed/jupyterhub-setup and shares the bucket under the `jhub/` prefix.)

## Policy

| Setting | Value |
|---|---|
| Idle threshold | `homeArchive.idleDays` (default 365; production LoomAI uses 180) since last activity **and** PVC at least that old. Emails state the period ("6 months", "a year"). |
| Storage | `gs://<bucket>/<hub>/<pvc-name>.tar.zst`, Archive class |
| Retention | 1 year (bucket lifecycle rule, `age >= 365` → delete) |
| Noncurrent versions | Deleted 30 days after being superseded |

`<hub>` is `loomai`; the prefix keeps the bucket shareable with other hubs.
Objects are keyed by PVC name because the hub derives the PVC name
(`loomai-user-<username>`) deterministically, so the restore path
needs nothing but the name of the PVC it is about to create.

## Components

```
                ┌──────────────── CronJob (weekly) ─────────────────┐
 hub API ──────►│ home-archiver archive --hub X                     │
 (candidates)   │   for each candidate:                             │
                │     pack pod (PVC mounted ro) ──tar|zstd──► GCS   │
                │     verify object, then delete PVC                │
                └───────────────────────────────────────────────────┘

 user spawns, PVC missing ─► hub creates PVC ─► restore pod
                                               home-archiver restore --pvc P
                                               (no archive → exit 0, no-op)
                             ─► user pod starts on the restored volume
```

All GCS access uses the `home-archiver` GCP service account
(`roles/storage.objectAdmin` on the bucket only), whose key is stored as the
`home-archiver-gcp-key` Secret in each namespace and mounted only by the
archiver CronJob and the pack/restore pods (`GOOGLE_APPLICATION_CREDENTIALS`).
The cluster does not use Workload Identity, hence the key. User pods never get
bucket credentials, so a user cannot read another user's archive.

## Archive object format

- `tar --numeric-owner --sparse -C <volume root> -cf - .` piped through
  `zstd -10`. Numeric owners keep uid/gid intact across images; `--sparse`
  keeps sparse files from being fully allocated on restore.
- Custom metadata: `hub`, `pvc`, `username`, `archived-at` (UTC ISO-8601),
  `sha256` (of the compressed stream), `original-capacity`.

## Archiver CLI

```
home-archiver report  --hub loomai [--user U]             # CSV to stdout, changes nothing
home-archiver archive --hub loomai [--limit N] [--user U] [--idle-days N] [--dry-run]
home-archiver pack    --hub X --pvc P --mount /data      # runs inside the pack pod
home-archiver restore --hub X --pvc P --mount /data      # runs inside the restore pod
```

Environment: `ARCHIVE_BUCKET`, `NAMESPACE`, `HUB_API_URL`, `HUB_API_TOKEN`,
`IDLE_DAYS` (default 365), `ARCHIVER_IMAGE`, `ARCHIVER_SERVICE_ACCOUNT`,
`POD_TIMEOUT` (pack pod, default 1800 s), `FENCE_GRACE` (default 60 s).

### Candidate selection

`GET /hub/api/archive/candidates?days=N` with
`Authorization: Bearer $ARCHIVER_API_TOKEN` (`hub/app/routes/archive_api.py`;
the endpoint does not exist while the token is unset). The hub returns users
whose most recent of `last_login` / server `last_activity` / `created_at` is
older than N days and whose server is stopped, with the PVC name for each.
Home PVCs are those labelled `component: user-storage` and named
`loomai-user-*`. Because the hub lists only idle users, a PVC it does not list
is "not idle", never an orphan.

`--user U --idle-days 0` limits a run to one account for an end-to-end test
(`archiver/deploy/test-one-user-job.yaml`); below 365 days `--user` is required.

### Safety checks before a PVC is deleted

1. PVC `creationTimestamp` is older than `IDLE_DAYS`.
2. No pod in the namespace mounts the PVC.
3. The pack pod exited 0 and the object exists with matching `sha256`, verified
   by downloading it again and decompressing it through `tar -t`.
4. The user is re-checked as idle immediately before deletion.
5. The PVC is added to the `home-archive-index` ConfigMap, and only then is
   it deleted, with a UID precondition so a PVC recreated under the same name
   is never deleted.

`--dry-run` performs selection and checks 1–2 and prints what would happen.

### Fencing

Before packing, the archiver annotates the PVC with
`home-archiver/archiving: <timestamp>`. Both hubs wait (up to the spawn
timeout) instead of mounting a fenced PVC; when the archiver deletes it, the
waiting spawn creates a new PVC and restores it. The archiver then sleeps
`FENCE_GRACE` (60 s) so any spawn that read the PVC just before the fence has
created its pod, checks for mounts, and only then packs. The fence is removed
if the archive fails, and hubs ignore a fence older than 2 hours (a crashed
run). Because of that expiry, the archiver deletes only if its own fence is
still on the PVC and less than 90 minutes old; a slower archive keeps the PVC
and is retried next run, so a hub can never be ignoring a fence while the PVC
it protects is deleted.

## Restore

Triggered by the hub only when the user's PVC does **not** exist at spawn time
**and** the PVC is listed in the `home-archive-index` ConfigMap, so normal
spawns and brand-new users pay nothing. If the index cannot be read the hub
attempts the restore anyway (the restore pod is a no-op without an archive).
The entry is removed once the restore succeeds.

While it runs, the spawn progress page shows "Restoring your home directory
from the archive. This can take a few minutes..." and then "Your home
directory has been restored", in the spawn progress stream (`spawn.py`) ahead
of the pod's own status.

1. The hub creates the PVC, annotated `home-restore: pending`. A spawn that
   loses the create race (HTTP 409) re-reads the PVC and waits for the same
   restore rather than starting the user's pod early.
2. The hub starts a restore pod (archiver image, `home-archiver` service account,
   PVC mounted read-write) running `home-archiver restore`. The pod name is
   derived from the PVC name, so concurrent spawns and retries after a hub
   restart join the one existing worker instead of starting a second.
   If the archive records a larger `original-capacity` than the new PVC, the
   restore pod expands the PVC and waits for the filesystem to grow first.
3. The restore pod exits 0 without changes if there is no archive object, or if
   the volume already contains files (other than `lost+found`). Otherwise it
   streams the object through `zstd -d | tar --numeric-owner -xpf -` into a
   staging directory (`.home-restore-staging`), writes `.home-restore-incomplete`,
   moves the tree into the volume root, then replaces the marker with
   `.restored-from-archive` (archive date). An interrupted extract is redone
   from scratch; an interrupted move is resumed. A partly restored volume is
   therefore never mistaken for the user's own files.
4. The hub waits for the restore pod (bounded by the spawn timeout), deletes it,
   and starts the user pod. A failed restore fails the spawn with a clear
   message rather than handing the user an empty home.

The archive object is left in place after a restore; the 1-year lifecycle rule
removes it. If the user is archived again later, the new object supersedes it
(the old version is kept for 30 days).

## Email notices

With email on, each (weekly) run:

1. Warns users who will be eligible within `WARN_DAYS` (30): one email per idle
   spell, at most `MAX_WARNINGS` (200) per run, recorded in the
   `home-archive-notices` ConfigMap. A user without an address is recorded
   too, so their PVC is not held back forever.
2. Archives only eligible PVCs whose warning is at least `WARN_DAYS` old, then
   emails an "archived" notice and drops the record.
3. Drops the record of anyone who came back, so a later idle spell gets a new
   warning.

`--dry-run` logs who would be warned and sends nothing. Email is on only when
`homeArchive.notify.hubUrl` is set (the public URL used in the emails) and the
SMTP Secret exists in the release namespace:

```
kubectl -n loomai create secret generic home-archiver-smtp \
  --from-literal=host=<smtp host> --from-literal=port=587 \
  --from-literal=username=<user> --from-literal=password=<password> \
  --from-literal=from='FABRIC LoomAI <address>' --from-literal=reply_to=<address>
```

The Core API host and token come from the chart (`auth.fabricCoreAPI`, the
hub Secret), so no separate Core API Secret is needed.

Addresses come from the FABRIC Core API by UUID (the hub username):
`GET /core-api-metrics/people-details/<uuid>`, using the same services token
the hub has (`FABRIC_CORE_API_BEARER_TOKEN`; `/people/<uuid>` only accepts
user tokens). A 404 (no such FABRIC person) means no address. Any other lookup
or SMTP error leaves the user unwarned, to be retried next run, and they are
not archived until warned.

## Hub integration

- `hub/app/spawner/pvc.py` — `ensure_user_pvc` waits out the archiving fence,
  creates a missing PVC `pending` only when it is listed in
  `home-archive-index`, and calls the restore.
- `hub/app/spawner/restore.py` — restore pod (bound to the PVC UID through the
  `home-archiver/pvc-uid` annotation; UID-conditional deletes), `done` marker
  (`hub.loomai.io/home-restore`), index clean-up, status messages.
- `hub/app/routes/archive_api.py` — candidates endpoint.
- `hub/app/routes/spawn.py` — streams the restore status to the spawn page.
- Helm: `homeArchive.*` values (`enabled`, `bucket`, `idleDays`, `image`,
  `cronJob.{enabled,schedule,dryRun,limit}`, `notify.{hubUrl,smtpSecret,warnDays,maxWarnings}`);
  templates under `templates/home-archive/` plus the hub ConfigMap, Secret
  (`ARCHIVER_API_TOKEN`) and Role (PVC and ConfigMap `patch`).

## GCP setup (one time)

See `archiver/deploy/gcp-setup.sh`: bucket with Archive default class,
versioning, soft delete and the lifecycle rules above; the `home-archiver`
service account with object admin on the bucket; a key for it stored as the
`home-archiver-gcp-key` Secret in the `loomai` namespace (`NAMESPACES=loomai`).
Project Editor is enough to run it.

Key rotation: delete the Secret, re-run the script, then
delete the old key with `gcloud iam service-accounts keys delete`.
