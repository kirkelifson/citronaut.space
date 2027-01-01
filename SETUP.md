# Setup

## Clone and preview

```sh
git clone https://github.com/kirkelifson/citronaut.space.git
cd citronaut.space
```

The clone includes the replay and sports archives, not the parking database or generated JSON. Use an existing `parking.sqlite` archive, copy an existing replay export into `visualization/data/`, or record a first poll below. A first poll lets you preview current readings; it does not recreate historical data.

With Python 3.9+, export from `parking.sqlite` in the checkout (skip this step if you already have the JSON), then serve the replay:

```sh
python3 visualization/export.py
python3 -m http.server 8143 --bind 127.0.0.1 --directory visualization
```

Open <http://127.0.0.1:8143/>. The exporter reads SQLite without writing to it and creates `index.json` and monthly JSON files. For a database elsewhere, pass `--db /absolute/path/parking.sqlite`; the exporter does not load `.env`. Use `--out` to choose a different output directory.

If a read-only export cannot open a WAL database, make a snapshot in a scratch directory and export from it. Change the journal mode only on the snapshot:

```sh
snapshot="$(mktemp -d)/parking.sqlite"
sqlite3 /absolute/path/parking.sqlite ".backup '$snapshot'"
sqlite3 "$snapshot" 'PRAGMA journal_mode=DELETE;'
python3 visualization/export.py --db "$snapshot"
```

## Record parking data

Install Chrome or Chromium, [mise](https://mise.jdx.dev/), and the SQLite CLI. From the checkout:

```sh
mise install ruby@4.0.10
export PATH="$(mise where ruby@4.0.10)/bin:$PATH"
bundle install
export DB_PATH="$PWD/parking.sqlite"
bundle exec ruby create_database.rb  # Only for a new archive
LOG_LEVEL=info bundle exec ruby parking_scrape.rb
sqlite3 "$DB_PATH" 'SELECT name, available, total, created_at FROM parking ORDER BY id DESC LIMIT 9;'
```

To use an existing archive, set `DB_PATH` to its absolute path and skip initialization. The scraper needs write access to the database and its directory. If Ferrum cannot find Chrome or Chromium, set `BROWSER_PATH` to the executable. Readings use local wall time (`TZ=America/New_York` by default); keep the same time zone when adding to an existing archive. Use SQLite’s `.backup` for live backups, not a copy of the main file in WAL mode.

The scraper runs one poll per invocation and exits nonzero on failure. To collect automatically, run it every five minutes as the same user. Set `DB_PATH`, `BROWSER_PATH` if needed, and `TZ` in the job environment or an untracked `.env` in the checkout. Replace the checkout and Ruby `bin` paths with their absolute paths; the latter comes from the `mise where` command above:

```cron
*/5 * * * * cd /path/to/checkout && PATH=/path/to/ruby/bin:/usr/bin:/bin LOG_LEVEL=info bundle exec ruby parking_scrape.rb >> "$HOME/citronaut.space.log" 2>&1
```

## Deploy to AWS

The replay runs in the browser. Serve it from a private S3 bucket through CloudFront; keep the scraper, sports jobs, and SQLite on the existing collector. Site traffic never hits that machine. If the collector is offline, CloudFront can still serve the uploaded data. No AWS web server, container service, load balancer, or database is needed.

### First deploy

Use AWS CLI v2 with an authenticated, non-root deployment profile and Python 3.9+. The stack uses the CloudFront **Free flat-rate plan**, which requires an eligible AWS paid-plan account; the distribution itself starts at $0/month.[1] Run the stack in `us-east-1` for CloudFront WAF. Before the first upload, confirm the plan is `ACTIVE`; WAF can be charged at standard rates before the plan takes effect.[2]

```sh
aws cloudformation deploy --region us-east-1 --stack-name citronaut-replay \
  --template-file deploy/aws.yaml --no-fail-on-empty-changeset

output() {
  aws cloudformation describe-stacks --region us-east-1 --stack-name citronaut-replay \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue | [0]" --output text
}
aws pricing-plan-manager get-subscription --region us-east-1 \
  --arn "$(output PricingPlanArn)" --query 'subscription.status' --output text
```

Once it reports `ACTIVE`, export into a fresh directory, or set `export_dir` to an existing export and skip the first two commands:

```sh
export_dir="$(mktemp -d)"
python3 visualization/export.py --db /absolute/path/parking.sqlite --out "$export_dir"
```

If you have current `football-games.json`, `basketball-games.json`, or `baseball-games.json` snapshots, put them in `export_dir` before publishing. Otherwise the bundled archive for that sport is used. Keep publishing the current snapshots if the collector is newer than Git.

```sh
python3 deploy/publish.py --data "$export_dir" --bucket "$(output BucketName)"
```

To inspect a public-only build without AWS credentials:

```sh
public_dir="$(mktemp -d)"
python3 deploy/publish.py --data "$export_dir" --output "$public_dir"
python3 -m http.server 8143 --bind 127.0.0.1 --directory "$public_dir"
```

Smoke-test CloudFront before changing DNS. Open the first URL in a browser and scrub to a different month. Confirm the exact shard named by the manifest loads through CloudFront and the same object is denied by the S3 REST endpoint:

```sh
base="https://$(output CloudFrontDomain)"
curl -fsSI "$base/"
month=$(curl -fsS "$base/data/index.json" | python3 -c 'import json,sys; print(json.load(sys.stdin)["months"][0]["url"])')
curl -fsSI --compressed "$base/$month"
curl -sS -o /dev/null -w '%{http_code}\n' "https://$(output BucketOrigin)/$month"  # Expect 403
```

### Custom domain and Cloudflare

The default CloudFront hostname is useful for staging. Use the ACM-backed hostname below for production TLS 1.2+; when using only the default certificate, CloudFront's minimum is TLS 1.0.[8]

1. Request a **public ACM certificate in `us-east-1`** covering `citronaut.space`.[4] Add its validation CNAME at Cloudflare as **DNS only**, without flattening that validation record, and leave it in place for renewal.[5][6] Wait for ACM to show `Issued`.
2. Re-run the deploy command with `--parameter-overrides SiteDomain=citronaut.space CertificateArn="$cert_arn"`, where `cert_arn` is the issued certificate ARN. Once the distribution is deployed, test the hostname without changing DNS: `curl -fsSI --connect-to "citronaut.space:443:$(output CloudFrontDomain):443" https://citronaut.space/`.
3. Point a **DNS-only** Cloudflare CNAME at `$(output CloudFrontDomain)`, using `@` for the apex (Cloudflare flattens it).[5] Keep the existing DNS target for rollback and rerun the smoke test on `https://citronaut.space` after cutover. Open tabs may need a reload when switching between Compose and AWS; the two deployments serve different asset URLs. CloudFront already does edge caching, HTTPS and WAF; a second HTTP proxy isn't needed. If you specifically want Cloudflare's HTTP proxy, test it after DNS-only works, use **Full (strict)** TLS and don't force caching of `/`, `/index.html`, or `/data/*`.[6][7] The CloudFront hostname remains reachable; proxying DNS alone doesn't make Cloudflare an access-control boundary.

### Updates, recovery, and cost

- Start with a daily refresh. Run export and publish serially on the existing collector, from the same checkout that owns the live site. Skip publishing if export fails. Use a fresh export directory each run and copy in the latest reviewed sports snapshots. For unattended uploads, use short-lived AWS credentials with `s3:ListBucket` on the site bucket and `s3:PutObject` on `assets/*`, `data/*`, and `index.html`; keep stack administration and credentials off the public site. The bucket is for public artifacts only, although direct access is blocked. Do not upload SQLite, backups, `.env`, or the checkout.
- The publisher validates the export and uploads every immutable dependency before changing the parking manifest or HTML. The HTML, manifest, and sports JSON each refresh at the edge within about one minute under normal conditions; no routine invalidations are needed. These updates are not one transaction: if an upload fails late, earlier objects may already be updated. The command reports where it stopped. Retry with the same export and checkout, or restore the changed objects to their known-good S3 versions and smoke-test again.
- S3 keeps noncurrent versions for 30 days. Keep source SQLite backups separately and monitor storage growth before increasing the publish frequency. Do not blanket-expire `assets/` keys: older content-addressed objects can still be referenced, including by prior versions of the manifest.
- Free includes **1 million viewer requests and 100 GB/month** plus a **5 GB S3 Standard storage credit**.[1][2] As a planning example, 3,000 users visiting four times at 40 requests and 1 MB per visit would use about 480,000 requests and 12 GB; long archive browsing and bots can raise those numbers. S3 requests and storage beyond the credit are billed separately.[2][3] Set a small AWS Budget alert, monitor CloudFront plan usage, and consider Pro ($15/month) only if sustained traffic approaches the Free allowance. AWS can adjust delivery for substantial sustained excess even though the plan has no overage charges.[1][2]

To restore a parking manifest, find the intended version ID under **Show versions** in the S3 console, then publish that exact version as current. For other mutable objects, set `key` to the intended object and use `text/html; charset=utf-8` for `index.html`.

```sh
bucket="$(output BucketName)"
key=data/index.json
backup="$(mktemp)"
aws s3api get-object --region us-east-1 --bucket "$bucket" --key "$key" \
  --version-id "$known_good_version_id" "$backup" &&
aws s3 cp "$backup" "s3://$bucket/$key" --region us-east-1 \
  --content-type application/json --cache-control 'public,max-age=0,s-maxage=60'
```

### Sources

[1] https://docs.aws.amazon.com/PricingPlanManager/latest/UserGuide/plans.html — AWS Flat-Rate Plans: Available Plans
[2] https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/flat-rate-pricing-plan.html — Amazon CloudFront: Flat-rate pricing plans
[3] https://docs.aws.amazon.com/solutions/latest/automated-security-response-on-aws/cost.html — AWS: Sample S3 costs in us-east-1
[4] https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/cnames-and-https-requirements.html — Amazon CloudFront: TLS certificate requirements
[5] https://developers.cloudflare.com/dns/cname-flattening/set-up-cname-flattening — Cloudflare: CNAME flattening
[6] https://developers.cloudflare.com/dns/proxy-status/use-cases — Cloudflare: DNS proxy status
[7] https://developers.cloudflare.com/ssl/origin-configuration/ssl-modes/full-strict — Cloudflare: Full (strict) TLS mode
[8] https://docs.aws.amazon.com/cloudfront/latest/APIReference/API_ViewerCertificate.html — Amazon CloudFront: Viewer certificate and minimum TLS policy

## Deploy with Docker Compose

Place container-readable exports on the web host in `visualization/data/`, or set `PARKING_DATA_DIR` to the absolute path of an existing export directory. If collection runs elsewhere, transfer the JSON, not the SQLite database or scraper configuration. Schedule the parking export separately; Compose does not run it.

```sh
docker compose up -d --build
curl -fsS http://127.0.0.1:8143/data/index.json -o /dev/null
docker compose logs --tail=50 replay football basketball baseball
```

Point an HTTPS reverse proxy at `127.0.0.1:8143`; keep the published port on loopback. Use `REPLAY_PORT` to change it and update the proxy and health check accordingly. The Python preview server is for local use only.

## Preserve sports history

Football (August–January), basketball (October–April), and baseball (February–June, covering both men's baseball and softball) refresh only the active season, once a day during those windows. January football belongs to the previous fall; basketball seasons are labeled by their spring ending year. Outside those windows the workers make no upstream requests. Older seasons are served from SQLite or the bundled JSON, not rebuilt from ESPN. Historical backfills are manual.

Keep and back up the `football-cache`, `basketball-cache`, and `baseball-cache` volumes (`docker compose down -v` deletes them). The football and basketball workers persist games to SQLite before publishing JSON; the baseball worker keeps its archive and raw source cache in `baseball-cache`. After each season, copy the published snapshots to a staging directory, review them for regressions, then update and commit the matching `visualization/*-games.json` files. That gives a new clone the same history even if the volumes or ESPN go away. Do not commit the SQLite files.

```sh
snapshot="$(mktemp -d)"
docker compose cp football:/state/football-games.json "$snapshot/football-games.json"
docker compose cp basketball:/state/basketball-games.json "$snapshot/basketball-games.json"
docker compose cp baseball:/state/baseball-games.json "$snapshot/baseball-games.json"
```

If a published JSON file is missing but its SQLite volume still exists, use the corresponding sync script with `--seed-only --db /path/to/archive.sqlite --output /path/to/snapshot.json` to regenerate it without contacting upstream.

Baseball runs a live worker from February through June (both the baseball and softball seasons); outside that window it makes no upstream requests. For an off-season rebuild of a finished season, install Poppler and curl, then run:

```sh
python3 visualization/sync_baseball.py --cache-dir /path/to/baseball-source-cache
```

The importer defaults to the newest season (the live one February–June, otherwise the latest finished one), keeps the other years intact, and verifies finals against [UCF schedules](https://ucfknights.com/sports/baseball/schedule/season/2026) and official box scores. Pass `--from-year` to select a specific season or `--offline` to reuse a populated source cache. Review and commit the resulting `visualization/baseball-games.json`; rebuild the replay image to deploy new bundled archives. Recorded inning scores are distinct from estimated timing and simulated play.

## Check changes

Use Node 24 and Python 3.13 to match CI. After the Ruby setup above, run the checks for the area you changed:

```sh
npm ci --ignore-scripts
npm run lint && npm run check:syntax && npm test
python3 -m unittest discover -s visualization
python3 -m unittest discover -s test -p 'test_aws_publish.py'
cfn-lint -r us-east-1 -t deploy/aws.yaml  # Install cfn-lint for AWS template checks
bundle exec rubocop && bundle exec ruby test/test_parking_scrape.rb
docker compose config --quiet
```

See [CI](.github/workflows/ci.yml) for the full gate and [map credits](visualization/MAP-SOURCES.md) for map inputs and regeneration notes.
