# Cloudflare cutover (NIK-869)

Goal: serve the landing site with five security headers at $0, preserve analytics and downloads, and measure crawler access.
Done when: staging and production pass the browser gates, HTTPS crawl, header checks, and crawler visibility checks below.

Diagnosis (5 Dec 2026): GitHub Pages does not interpret `_headers`; adding that file alone cannot change live responses.
`publish.py` still publishes to `gh-pages`. A DNS proxy alone also does not interpret a Pages `_headers` file.
Use Cloudflare Pages for this policy. No DNS change is safe until account access and the complete zone export exist.

## Access required

- Cloudflare account ID and a token with **Account / Cloudflare Pages / Edit**, scoped to the intended account.
- Zone access for `invoicesnap.work`: DNS edit, zone read, analytics read, and dashboard access for certificates and crawler settings.
- Registrar access to change authoritative nameservers and manage DNSSEC DS records, if Cloudflare is not already authoritative.
- Store the token through `vault-set CLOUDFLARE_API_TOKEN`; store the account ID through `vault-set CLOUDFLARE_ACCOUNT_ID`.
  Never place either credential in this repository or a command transcript.

A Pages token does not grant registrar access. Missing access means **Blocked**, with all live DoD items left open.
Do not enable billing, Log Explorer, paid Workers, or paid Bot Analytics to bypass this limit.

## 1. Save the current state

Save the full DNS zone export, current nameservers, DNSSEC configuration, GitHub Pages settings and last deployed commit under `~/.cache/nik-869/`.
A public DNS query is a cross-check, not a complete zone export:

```sh
mkdir -p "$HOME/.cache/nik-869"
dig +noall +answer invoicesnap.work NS
dig +noall +answer invoicesnap.work A
dig +noall +answer invoicesnap.work AAAA
dig +noall +answer app.invoicesnap.work CNAME
curl --fail --silent --show-error --head https://invoicesnap.work/
curl --fail --silent --show-error --head https://app.invoicesnap.work/
```

Import **every** existing record, including mail, TXT, CAA and verification records.
Copy the exact `app.invoicesnap.work` Netlify CNAME, with DNS-only status. Do not proxy, rename or retarget it.
Compare the full old and new zones before changing delegation. Keep old authoritative DNS and GitHub Pages available for rollback.

## 2. Stage Pages before changing DNS

Use a Direct Upload Pages project named `invoicesnap-landing`, production branch `main`.
This preserves the existing local build and avoids relying on GitHub Actions. Direct Upload cannot later become Git integration in place.
Install a reviewed, pinned Wrangler version outside this repository, then use its executable as `wrangler` below.

```sh
heavy python3 build.py --check
heavy python3 tests/test_security_headers.py
wrangler pages project create invoicesnap-landing --production-branch main
wrangler pages deploy dist --project-name invoicesnap-landing --branch nik-869-preview
```

Record the exact deployment URL and source SHA. Pages preview responses have `X-Robots-Tag: noindex`; retain that protection.
Set `PREVIEW` to the deployment URL returned by Wrangler, then inspect an HTML page, an asset and a tool page:

```sh
curl --fail --silent --show-error --head "$PREVIEW/"
curl --fail --silent --show-error --head "$PREVIEW/assets/tool.js"
curl --fail --silent --show-error --head "$PREVIEW/invoice-generator/"
```

Require HSTS, CSP, `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`, and Permissions-Policy.
Run the preview header and PDF/Word/Excel download checks. `ga.js` deliberately disables tracking outside `invoicesnap.work`;
a native `pages.dev` visit cannot prove tracker delivery. Use the local TLS regression under the production hostname for SDK/CSP compatibility,
then prove real analytics and consent on `invoicesnap.work` immediately after cutover.
A plain Python file server does not apply `_headers`; local checks must use Wrangler Pages dev or an explicit header-aware fixture.
Run heavy browser commands through `heavy`; keep all temporary files under `~/.cache`.

The build adds exact rendered-script hashes to the source policy; `dist/_headers` is the deployable artifact.
Legacy homepage event attributes require `script-src-attr unsafe-inline`; executable script blocks use hashes, without unsafe-inline or eval.
The file must remain within Pages limits: 100 rules and 2,000 characters per header line.
These rules apply to static responses, not Pages Functions. Any future Functions route needs equivalent headers in its response code.

## 3. Move DNS authority without moving the site

If Cloudflare is not authoritative, add the domain on the **Free** plan with the imported records **DNS only**.
Resolve DNSSEC delegation correctly: remove the old DS record before changing nameservers; enable the new DS only after Cloudflare DNSSEC is active.
Change registrar nameservers only after the zone comparison passes. Wait until Cloudflare marks the zone Active and public resolvers agree.
At this stage the apex must still serve GitHub Pages, and the app CNAME must still serve Netlify.

Keep the apex DNS-only while Universal SSL provisions. Cloudflare says issuance can take 15 minutes to 24 hours after activation.
Do not proxy traffic before an active certificate covers `invoicesnap.work`. Keep Full (strict) TLS; never use Flexible.
Recheck the app CNAME and HTTPS after the authority change. If any record differs unexpectedly, restore the saved record immediately.

## 4. Attach the apex and switch

Deploy the reviewed, merged `origin/main` artifact to the Pages production branch:

```sh
wrangler pages deploy dist --project-name invoicesnap-landing --branch main
```

In Pages > `invoicesnap-landing` > Custom domains, attach **only** `invoicesnap.work`.
An apex Pages domain must be a zone in the same Cloudflare account. Use the Pages attachment workflow; a standalone DNS CNAME is insufficient.
Keep the existing apex origin until the Pages domain/certificate status is ready for the switch.
If the workflow cannot provision safely before changing the apex, stop and retain GitHub Pages until a no-outage path is verified.
Switch only the apex records to the target shown by Pages; inspect its DNS change before confirming.
Do not add `includeSubDomains` or preload to HSTS without a separate review of every subdomain.

Turn **Bot Fight Mode off**. Keep AI crawler block rules, AI Labyrinth and managed robots changes off.
Allow Googlebot, Bingbot, OAI-SearchBot, PerplexityBot and Claude-SearchBot. Do not add a UA-based security bypass.
Disable conflicting cache rules, challenges, redirects or Access protection on the public landing hostname.

## 5. Verify production, then record acceptance

```sh
curl --fail --silent --show-error --head https://invoicesnap.work/
heavy python3 check_site.py --base https://invoicesnap.work
heavy python3 gate_browser.py --base https://invoicesnap.work /invoice-generator/ /estimate-generator/
dig +noall +answer app.invoicesnap.work CNAME
curl --fail --silent --show-error --head https://app.invoicesnap.work/
```

Require HTTP 200, all five expected headers and normal certificate validation without `-k`.
Repeat on `/robots.txt`, the sitemap, a nested HTML page and an asset. Compare published HTML/JS bytes to this exact `dist/`.
Use browser evidence for real tracker delivery, Consent Mode and downloads; a 200 response alone does not prove these work.
Capture source SHA, deployment URL, TLS/headers, crawler settings and unchanged app CNAME on the issue.
Do not run `publish.py` as the Pages release command: it continues to update only the GitHub fallback.
For subsequent Pages releases, build from clean, reviewed merged main, run the same gates, deploy with Wrangler, then verify live bytes.

## 6. Crawler visibility is sampled analytics, not complete raw logs

Cloudflare's current Free offering includes AI Crawl Control. Free detection uses self-reported user agents, not verified crawler identity.
Open the zone's AI Crawl Control; filter hostname `invoicesnap.work`, time range, and each required crawler. Export counts/statuses as CSV.
Googlebot and BingBot appear in Cloudflare's bot reference; confirm their rows and usable filters in this account before accepting visibility.
A synthetic `curl -A Googlebot` is only an access smoke test and must never count as a genuine Google crawl.

Current Observability docs also list sampled `httpRequestsAdaptive` analytics on all plans, without an extra charge, with at least 31 days' retention.
In Observability > Logs, choose sampled **HTTP requests**, scope the landing zone/hostname, and inspect available crawler/UA/path/status fields.
Fields and sampling depend on the plan. Save the actual supported query/export and sampling indication; do not enable paid `http_requests` ingestion.
If the Free account cannot expose Google/Bing rows or required fields, record **unknown: Free-plan visibility unavailable**, leave that DoD item open,
and ask for a $0 alternative or a scope decision. Never report missing permissions, unsupported filters or an empty sample as zero crawls.

Full Bot Analytics is Business/Enterprise. Legacy Log Explorer has no free version. Neither is required or authorized here.
Do not claim complete raw HTTP access logs or verified bot identity from Free sampled analytics.

Record crawl-rate and indexed-URL growth in the existing weekly measurement report from the Monday following the actual cutover.
Use Search Console/Bing data for indexing; identify its source separately from Cloudflare request counts.

## Rollback

For a bad Pages deployment, roll back to the last retained, verified production deployment in Pages, then check live bytes and headers.
For a hostname/TLS failure, restore saved apex DNS records to GitHub Pages with DNS-only status; keep the GitHub custom domain/certificate intact.
Recheck the app CNAME and HTTPS. Do not change app DNS or delete its Netlify binding.
If authority itself fails, restore registrar nameservers and matching DNSSEC state from the snapshot; propagation can delay recovery.
Keep both origins serving during propagation. Zero downtime is a verified outcome, not a guarantee made before migration.

## Primary references (checked 5 Dec 2026)

- [Headers and Functions exception](https://developers.cloudflare.com/pages/configuration/headers/)
- [Pages limits](https://developers.cloudflare.com/pages/platform/limits/)
- [Direct Upload](https://developers.cloudflare.com/pages/get-started/direct-upload/)
- [Pages token permissions](https://developers.cloudflare.com/pages/how-to/use-direct-upload-with-continuous-integration/)
- [Wrangler Pages commands](https://developers.cloudflare.com/workers/wrangler/commands/pages/)
- [Custom apex domains](https://developers.cloudflare.com/pages/configuration/custom-domains/)
- [Nameserver/DNSSEC migration](https://developers.cloudflare.com/dns/zone-setups/full-setup/setup/)
- [Universal SSL activation](https://developers.cloudflare.com/ssl/edge-certificates/universal-ssl/enable-universal-ssl/)
- [AI Crawl Control availability](https://developers.cloudflare.com/ai-crawl-control/)
- [Free crawler identification](https://developers.cloudflare.com/ai-crawl-control/features/manage-ai-crawlers/)
- [AI analytics and export](https://developers.cloudflare.com/ai-crawl-control/features/analyze-ai-traffic/)
- [Crawler reference, including Google/Bing](https://developers.cloudflare.com/ai-crawl-control/reference/bots/)
- [Sampled HTTP dataset availability](https://developers.cloudflare.com/observability/logs/datasets/)
- [Bot Analytics plan restrictions](https://developers.cloudflare.com/bots/bot-analytics/)
- [Legacy Log Explorer pricing](https://developers.cloudflare.com/observability/logs/log-explorer/pricing/)
