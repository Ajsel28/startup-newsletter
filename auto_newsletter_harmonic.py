
import os
import time
import json
import requests
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import gspread
from google.oauth2.service_account import Credentials

# OpenAI (official client)
from openai import OpenAI
from dotenv import load_dotenv

load_dotenv()  

HARMONIC_KEY = os.environ.get("HARMONIC_API_KEY")
OPENAI_KEY = os.environ.get("OPENAI_API_KEY")
GOOGLE_CREDS = os.environ.get("GOOGLE_CREDS_PATH", "credentials.json")
SHEET_NAME = os.environ.get("SHEET_NAME", "Startup Data")
GMAIL_EMAIL = os.environ.get("GMAIL_EMAIL")
GMAIL_APP_PASSWORD = os.environ.get("GMAIL_APP_PASSWORD")

# Harmonic base
HARMONIC_BASE = "https://api.harmonic.ai"
# small safety delay so we don't exceed 10 req/sec
SAFETY_DELAY = 0.13

openai_client = OpenAI(api_key=OPENAI_KEY)

session = requests.Session()
session.headers.update({
    "accept": "application/json",
    "apikey": HARMONIC_KEY
})

def read_companies_from_sheet():
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive"
    ]
    creds = Credentials.from_service_account_file(GOOGLE_CREDS, scopes=scopes)
    gc = gspread.authorize(creds)
    spreadsheet = gc.open(SHEET_NAME)
    sheet = spreadsheet.worksheet("Grace data project")  
    rows = sheet.get_all_records()  
    return rows

# === Harmonic helpers ===
def harmonic_post_companies(params=None, json_body=None):
    url = f"{HARMONIC_BASE}/companies"
    r = session.post(url, params=params, json=json_body, timeout=30)
    time.sleep(SAFETY_DELAY)
    return r

def harmonic_search_by_name(name, size=5):
    url = f"{HARMONIC_BASE}/search/companies_by_keywords"
    payload = {"keywords": name, "size": size}
    r = session.post(url, json=payload, timeout=20)
    time.sleep(SAFETY_DELAY)
    if r.status_code == 200:
        return r.json().get("results") or r.json().get("companies") or []
    return []

def get_enrichment_status(enrichment_id_or_urn):
    url = f"{HARMONIC_BASE}/enrichment_status"
    params = {"ids": enrichment_id_or_urn}
    r = session.get(url, params=params, timeout=20)
    time.sleep(SAFETY_DELAY)
    if r.status_code == 200:
        data = r.json()
        if isinstance(data, list):
            return data[0] if data else None
        return data
    params = {"urns": enrichment_id_or_urn}
    r2 = session.get(url, params=params, timeout=20)
    time.sleep(SAFETY_DELAY)
    if r2.status_code == 200:
        data = r2.json()
        if isinstance(data, list):
            return data[0] if data else None
        return data
    return None

def enrich_company_by_domain(domain):
    params = {"website_domain": domain}
    r = harmonic_post_companies(params=params)
    if r.status_code == 200:
        return r.json()
    if r.status_code == 201:
        body = r.json()
        enrichment_id = body.get("entity_urn") or body.get("enrichment_id") or body.get("id")
        if enrichment_id:
            for i in range(20):
                st = get_enrichment_status(enrichment_id)
                if not st:
                    time.sleep(5)
                    continue
                status = (st.get("status") or "").upper()
                if status == "COMPLETE":
                    time.sleep(1)
                    return enrich_company_by_domain(domain)
                elif status in ("QUEUED", "IN_PROGRESS"):
                    time.sleep(5)
                    continue
                else:
                    print("Enrichment returned status:", status)
                    return None
        else:
            print("201 Enrichment triggered but no id in response; returning response body")
            return body
    else:
        print("Harmonic enrich error", r.status_code, r.text)
        return None

def safe_harmonic_for_row(row):
    domain_keys = ["website", "website_domain", "domain", "Site"]
    for k in domain_keys:
        if k in row and row[k]:
            domain = row[k]
            domain = domain.replace("https://", "").replace("http://", "").split("/")[0]
            return enrich_company_by_domain(domain)
    name = row.get("company") or row.get("Company") or row.get("name") or row.get("Name")
    if not name:
        return None
    hits = harmonic_search_by_name(name, size=3)
    if not hits:
        return None
    top = hits[0]
    website = top.get("website", {})
    domain = website.get("domain") or website.get("url")
    if domain:
        domain = str(domain).replace("https://", "").replace("http://", "").split("/")[0]
        return enrich_company_by_domain(domain)
    return top

def build_context_text(data):
    if not data:
        return ""
    parts = []
    for field in ("external_description", "short_description", "description"):
        v = data.get(field)
        if v and isinstance(v, str):
            parts.append(v.strip())
    for key in ("highlights", "snapshots", "employee_highlights"):
        v = data.get(key)
        if v:
            if isinstance(v, list):
                for item in v[:6]:
                    if isinstance(item, dict):
                        parts.append(item.get("text") or item.get("title") or json.dumps(item)[:250])
                    else:
                        parts.append(str(item)[:250])
            else:
                parts.append(str(v)[:500])
    combined = "\n\n".join([p for p in parts if p])
    return combined[:3500]

def summarize_with_openai(company_name, context_text):
    if not context_text:
        return None
    prompt = (f"Write a concise 1-2 sentence investor-friendly newsletter blurb about {company_name}. "
              f"Use the context below. Keep it factual, neutral, and readable:\n\n{context_text}")
    try:
        resp = openai_client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.2,
            max_tokens=180
        )
        return resp.choices[0].message.content.strip()
    except Exception as e:
        print("OpenAI error:", e)
        return None

def build_newsletter_html(rows):
    html = "<html><body>"
    html += "<h1>Auto Startup Newsletter</h1>"
    for r in rows:
        html += f"<h2>{r['company']}</h2>"
        if r.get("website"):
            html += f"<p><a href='{r['website']}'>{r['website']}</a></p>"
        html += f"<p>{r.get('summary', 'No summary available.')}</p>"
        html += "<hr/>"
    html += "</body></html>"
    return html

def send_email_gmail(html_content, subject, to_emails):
    if isinstance(to_emails, str):
        to_emails = [to_emails]
    msg = MIMEMultipart('alternative')
    msg['Subject'] = subject
    msg['From'] = GMAIL_EMAIL
    msg['To'] = ", ".join(to_emails)
    msg.attach(MIMEText(html_content, 'html'))
    with smtplib.SMTP('smtp.gmail.com', 587) as server:
        server.starttls()
        server.login(GMAIL_EMAIL, GMAIL_APP_PASSWORD)
        server.sendmail(GMAIL_EMAIL, to_emails, msg.as_string())
    print("Email sent to", to_emails)

def main():
    print("Reading companies from Google Sheet...")
    rows = read_companies_from_sheet()
    print(f"Loaded {len(rows)} rows from sheet.")
    
    # For initial testing, only process first 3 rows
    rows = rows[:3]

    newsletter_entries = []
    for i, row in enumerate(rows, start=1):
        company_label = row.get("company") or row.get("Company") or row.get("name") or "Unknown"
        print(f"[{i}/{len(rows)}] Processing: {company_label}")
        try:
            data = safe_harmonic_for_row(row)
            if not data:
                print("  No Harmonic data found for:", company_label)
                newsletter_entries.append({"company": company_label, "website": "", "summary": "No data from Harmonic."})
                continue
            website_url = None
            if isinstance(data, dict):
                w = data.get("website", {})
                if isinstance(w, dict):
                    website_url = w.get("url") or w.get("domain")
                else:
                    website_url = w
            context = build_context_text(data)
            summary = summarize_with_openai(company_label, context) if context else None
            newsletter_entries.append({"company": company_label, "website": website_url or "", "summary": summary or "No summary available."})
        except Exception as e:
            print("  Error processing row:", e)
            newsletter_entries.append({"company": company_label, "website": "", "summary": "Error during processing."})
        time.sleep(SAFETY_DELAY)

    html = build_newsletter_html(newsletter_entries)
    
    # recipients = ["ajselbudlla@gmail.com"] 
    # send_email_gmail(html, "Auto startup newsletter", recipients)
    print(html)

if __name__ == "__main__":
    main()
