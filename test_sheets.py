# test_sheets.py
import os
from google.oauth2.service_account import Credentials
import gspread
from dotenv import load_dotenv

load_dotenv()

GOOGLE_CREDS = os.environ.get("GOOGLE_CREDS_PATH", "credentials.json")
SPREADSHEET_NAME = "Grace data project"
WORKSHEET_NAME = "Grace data project"

scopes = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive"
]

creds = Credentials.from_service_account_file(GOOGLE_CREDS, scopes=scopes)
gc = gspread.authorize(creds)

# Open spreadsheet by name
spreadsheet = gc.open(SPREADSHEET_NAME)

# Open specific worksheet/tab by name
sheet = spreadsheet.worksheet(WORKSHEET_NAME)

rows = sheet.get_all_records()
print("Rows loaded:", len(rows))
print(rows[:3])  # print first 3 rows
