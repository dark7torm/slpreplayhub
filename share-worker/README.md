# Share links

The desktop app runs on each person's own computer, so a link to it only works there. To give out a link
anyone can open, the app uploads the zip to a small Cloudflare Worker that keeps it in an R2 bucket.
Links expire after at most 30 days, and a revoked link is deleted from the bucket.

## One-time setup

You need a free Cloudflare account. R2's free tier covers 10 GB of storage and has no download fees.

Wrangler (Cloudflare's command-line tool) crashes on Node 23. If `npx wrangler --version` fails, run every
`npx wrangler ...` below as `npx -p node@22 -p wrangler@4 -- wrangler ...` instead.

1. Turn on R2 in the Cloudflare dashboard (R2 Object Storage), then sign in from here:

   ```sh
   cd share-worker
   npx wrangler login
   ```

2. Make the bucket, and have R2 clean up after itself: links expire after 30 days, and an upload
   that never finished is dropped after a day.

   ```sh
   npx wrangler r2 bucket create slp-share
   npx wrangler r2 bucket lifecycle add slp-share expire-links --expire-days 31
   npx wrangler r2 bucket lifecycle add slp-share drop-unfinished --abort-multipart-days 1
   ```

3. Pick an upload key (any long random string, for example from `openssl rand -base64 32`) and give it to the
   Worker, then deploy it:

   ```sh
   npx wrangler secret put SHARE_KEY
   npx wrangler deploy
   ```

   The deploy prints the Worker's address, like `https://slp-share.<your-subdomain>.workers.dev`.

4. Tell the app where it is:
   - **Releases:** in the GitHub repo, Settings › Secrets and variables › Actions, add `SHARE_URL`
     (the address from step 3) and `SHARE_KEY` (the same key). The build bakes them into the app.
   - **Docker or running from source:** set `SLP_SHARE_URL` and `SLP_SHARE_KEY` in `.env`.

Without these, the app still makes share links, but they point at the computer that made them.

## Limits

- Zips only, at most 2 GB a link (40 parts of 50 MB).
- The upload key ships inside the app, so treat it as a speed bump, not a lock: anyone who digs it out
  can upload. The caps above and the 30-day expiry bound what that can cost. If it's ever abused,
  `npx wrangler secret put SHARE_KEY` with a new key and release a new build.
