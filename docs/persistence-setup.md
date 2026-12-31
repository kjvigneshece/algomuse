# Data persistence setup (one time)

Render's filesystem is erased on every deploy, so AlgoMuse mirrors its
paper state (closed trades + open positions) to the `algomuse-data`
branch of this repo.

1. GitHub -> Settings -> Developer settings -> Fine-grained tokens ->
   Generate new token.
2. Repository access: only `kjvigneshece/algomuse`.
3. Permissions: Contents -> Read and write. Nothing else.
4. Render -> algomuse -> Environment -> add `GITHUB_TOKEN` with that
   token value. Never put it in code or chat.
5. Redeploy once. After that, history and open positions survive every
   redeploy and restart.
