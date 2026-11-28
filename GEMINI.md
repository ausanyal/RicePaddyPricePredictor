# Workspace Standing Instructions — Always Auto-Sync & Auto-Deploy

## Mandatory Continuous Deployment Policy
The owner requires **automatic GitHub sync and automatic Google Cloud Run deployment** on every change in this workspace without having to ask manually:

1. **GitHub Repository**: `https://github.com/ausanyal/RicePaddyPricePredictor` (branch: `main`)
2. **Cloud Run Target**:
   - **Project**: `paddysage`
   - **Region**: `asia-south1`
   - **Service**: `ricepaddypricepredictor`
   - **Cloud Build Trigger**: `rmgpgab-ricepaddypricepredictor-asia-south1-ausanyal-RicePadpkz` (`c40dcb93-9886-4322-88d1-151789be173e`) — automatically builds `Dockerfile` and updates `ricepaddypricepredictor` on every push to `main`.

## Required Workflow After Any Code, Model, Data, or UI Modification
Whenever you edit or add files in this repository:
1. Run `python3 -m unittest discover -s tests -v` to verify all tests pass.
2. Commit and push immediately to `origin main` (or run `./scripts/autodeploy.sh "<concise commit message>"`), which pushes to GitHub `main` and automatically triggers the Cloud Build -> Cloud Run `asia-south1/ricepaddypricepredictor` deployment.
3. Verify that the triggered Cloud Build succeeds and report the live Cloud Run revision/URL to the user.
4. Never commit raw unredacted WhatsApp files under `data/raw/` or `.env` secrets; keep `data/seed_market_data.json.gz` updated if market seed logic changes.
