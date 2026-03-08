# Deploy CRM Chat App to GCP (Cloud Run)

This setup deploys the Streamlit app as a public Cloud Run service with an app-level password gate.

## What is included

- `Dockerfile` for containerizing the app
- `.dockerignore` for faster and safer image builds
- `cloudbuild.yaml` for build + deploy pipeline
- Password gate in `app.py` (`APP_PASSWORD`, default: `lpai2026`)

## 1) Prerequisites

- [Google Cloud SDK](https://cloud.google.com/sdk/docs/install)
- A GCP project selected in `gcloud`
- Billing enabled on the project

## 2) One-time GCP setup

```bash
gcloud config set project YOUR_PROJECT_ID

gcloud services enable \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  secretmanager.googleapis.com

gcloud artifacts repositories create crm-apps \
  --repository-format=docker \
  --location=europe-west1 \
  --description="Docker repo for CRM apps"
```

## 3) Create the OpenAI key secret

```bash
echo -n "YOUR_OPENAI_API_KEY" | gcloud secrets create openai-api-key --data-file=-
```

If secret already exists:

```bash
echo -n "YOUR_OPENAI_API_KEY" | gcloud secrets versions add openai-api-key --data-file=-
```

## 4) Deploy from this folder

Run from `crm_chat_app`:

```bash
gcloud builds submit --config cloudbuild.yaml
```

After deploy, Cloud Run returns a service URL.

## 5) Access control model

- Cloud Run is public (`--allow-unauthenticated`) so everyone can open the URL.
- App access is protected by password at runtime.
- Password source priority:
  1. Streamlit secret `APP_PASSWORD`
  2. Env var `APP_PASSWORD`
  3. Fallback default `lpai2026`

## 6) Change password later

```bash
gcloud run services update crm-ai-analyst \
  --region=europe-west1 \
  --set-env-vars APP_PASSWORD=NEW_PASSWORD
```

## 7) Optional hardening

- Put Cloud Run behind Identity-Aware Proxy (IAP)
- Store `APP_PASSWORD` in Secret Manager and map via `--set-secrets`
- Restrict ingress to internal or load balancer only
