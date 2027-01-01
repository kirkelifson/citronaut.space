# AWS deployment plan

Status: **not deployed yet.** The target architecture is the one SETUP.md
documents: the site is static files in a private S3 bucket served by
CloudFront; the parking scraper and the three sports workers (football,
basketball, baseball) keep running on the collector machine and push fresh
data to S3. No AWS web server, containers, load balancer, or database.

Cloudflare's role: **DNS only.** CloudFront already provides TLS, WAF, and
edge caching; an orange-cloud proxy in front of it adds a second cache to
reason about for no gain. Use Cloudflare only to host the zone and the two
CNAME records below.

## Checklist

1. [ ] **Prerequisites.** AWS CLI v2 with a non-root profile, Python 3.9+,
       and an AWS account on a paid plan (the CloudFront Free flat-rate plan
       requires it; the distribution itself is $0/month).
2. [ ] **Deploy the stack** in `us-east-1` (needed for CloudFront WAF):

   ```sh
   aws cloudformation deploy --region us-east-1 --stack-name citronaut-replay \
     --template-file deploy/aws.yaml --no-fail-on-empty-changeset
   ```

3. [ ] **Confirm the flat-rate plan is ACTIVE** before serving traffic (WAF
       bills at standard rates until it is):

   ```sh
   output() { aws cloudformation describe-stacks --region us-east-1 \
     --stack-name citronaut-replay \
     --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue | [0]" --output text; }
   aws pricing-plan-manager get-subscription --region us-east-1 \
     --arn "$(output PricingPlanArn)" --query 'subscription.status' --output text
   ```

4. [ ] **Build and publish the content** from the collector checkout:

   ```sh
   export_dir="$(mktemp -d)"
   python3 visualization/export.py --db /absolute/path/parking.sqlite --out "$export_dir"
   # copy current football/basketball/baseball snapshots into $export_dir, then:
   python3 deploy/publish.py --data "$export_dir" --bucket "$(output BucketName)"
   ```

   Without copied snapshots the bundled archives ship instead — fine for the
   first deploy. Docker `compose cp` lines for all three sports are in
   SETUP.md ("Preserve sports history").

5. [ ] **Smoke-test on the CloudFront hostname** (see SETUP.md for the full
   curl sequence): load the site, scrub to a different month, confirm the
   manifest shard loads through CloudFront and returns 403 direct on S3.
6. [ ] **TLS for the apex.** Request a public ACM certificate in
       `us-east-1` for `citronaut.space`. In Cloudflare, add its validation
       CNAME as **DNS only** (no flattening of that record) and leave it in
       place for renewals. Wait for ACM to show `Issued`.
7. [ ] **Redeploy the stack with the domain:**

   ```sh
   aws cloudformation deploy --region us-east-1 --stack-name citronaut-replay \
     --template-file deploy/aws.yaml --no-fail-on-empty-changeset \
     --parameter-overrides SiteDomain=citronaut.space CertificateArn="$cert_arn"
   ```

   Test without touching DNS:
   `curl -fsSI --connect-to "citronaut.space:443:$(output CloudFrontDomain):443" https://citronaut.space/`

8. [ ] **Cut DNS.** In Cloudflare, point a **DNS-only** CNAME (proxy off) at
       `$(output CloudFrontDomain)`; use `@` for the apex (Cloudflare
       flattens it). Keep the previous DNS target around for rollback.
9. [ ] **Post-cutover smoke test** on `https://citronaut.space`, then retire
       the old Compose serving (open tabs may need a reload; the two
       deployments use different asset URLs).
10. [ ] **Daily refresh job** on the collector: run the parking export and
        `deploy/publish.py` serially from the checkout that owns the live
        site; skip publishing when the export fails; fresh export directory
        each run. Upload credentials only need `s3:ListBucket` on the site
        bucket plus `s3:PutObject` on `assets/*`, `data/*`, and `index.html`.
11. [ ] **Deploy the worker update on the collector** (still pending):

   ```sh
   cd /path/to/checkout && git pull --ff-only && docker compose up -d --build
   docker compose logs --tail=50 replay football basketball baseball
   ```

## If you ever want Cloudflare's proxy anyway

Only after DNS-only works end to end: switch the record to proxied, set SSL
mode to **Full (strict)**, and do not force caching of `/`, `/index.html`, or
`/data/*` (CloudFront's ~1-minute refresh would be defeated). DNS-only
proxied-off is the recommended steady state.

## Cost

Free tier covers 1M viewer requests + 100 GB/month on CloudFront and 5 GB of
S3 Standard; the bucket is far below that at current traffic. Set a small AWS
Budget alert. Full pricing notes: SETUP.md, "Updates, recovery, and cost".
