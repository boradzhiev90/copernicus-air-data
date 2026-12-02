import os
import csv
import hmac
import hashlib
import json
import requests
import numpy as np
from netCDF4 import Dataset
from datetime import datetime, timedelta, timezone

CDSE_USER = os.environ["CDSE_USER"]
CDSE_PASS = os.environ["CDSE_PASS"]
SECRET_KEY = os.environ["DATA_SECRET_KEY"].encode("utf-8")

# GPS координати за гр. Смолян
CITY_NAME = "Smolyan"
LAT = 41.5774
LON = 24.7011

def generate_signature(city, sat_date, no2_val, status):
    # Създаваме уникален криптографски печат (HMAC-SHA256) върху критичните данни
    payload = f"{city}|{sat_date}|{no2_val:.2f}|{status}".encode("utf-8")
    return hmac.new(SECRET_KEY, payload, hashlib.sha256).hexdigest()

def get_copernicus_token():
    url = "https://identity.dataspace.copernicus.eu/auth/realms/CDSE/protocol/openid-connect/token"
    data = {
        "client_id": "cdse-public",
        "username": CDSE_USER,
        "password": CDSE_PASS,
        "grant_type": "password",
    }
    response = requests.post(url, data=data, timeout=30)
    response.raise_for_status()
    return response.json()["access_token"]

def find_satellite_files():
    start_date = (datetime.now(timezone.utc) - timedelta(days=14)).strftime("%Y-%m-%dT00:00:00.000Z")
    catalog_url = "https://catalogue.dataspace.copernicus.eu/odata/v1/Products"
    odata_filter = (
        f"Collection/Name eq 'SENTINEL-5P' and "
        f"contains(Name,'L2__NO2___') and "
        f"ContentDate/Start gt {start_date} and "
        f"OData.CSC.Intersects(area=geography'SRID=4326;POINT({LON} {LAT})')"
    )
    params = {"$filter": odata_filter, "$orderby": "ContentDate/Start desc", "$top": 14}
    response = requests.get(catalog_url, params=params, timeout=30)
    response.raise_for_status()
    return response.json().get("value", [])

def download_and_read_no2(product_id, token):
    download_url = f"https://zipper.dataspace.copernicus.eu/odata/v1/Products({product_id})/$value"
    headers = {"Authorization": f"Bearer {token}"}
    temp_file = "temp_s5p.nc"

    with requests.get(download_url, headers=headers, stream=True, timeout=180) as r:
        r.raise_for_status()
        with open(temp_file, "wb") as f:
            for chunk in r.iter_content(chunk_size=16384):
                f.write(chunk)

    with Dataset(temp_file, "r") as nc:
        prod = nc.groups["PRODUCT"]
        lats = prod.variables["latitude"][0, :, :]
        lons = prod.variables["longitude"][0, :, :]
        no2  = prod.variables["nitrogendioxide_tropospheric_column"][0, :, :]
        qa   = prod.variables["qa_value"][0, :, :]

        dist = (lats - LAT) ** 2 + (lons - LON) ** 2
        idx = np.unravel_index(np.argmin(dist), dist.shape)
        val = float(no2[idx])
        quality = float(qa[idx])

    os.remove(temp_file)
    if quality < 0.75 or np.isnan(val):
        return None
    return val

if __name__ == "__main__":
    products = find_satellite_files()
    token = get_copernicus_token()
    
    result = None
    for prod in products:
        no2_val = download_and_read_no2(prod["Id"], token)
        if no2_val is not None:
            status = "Normal" if no2_val < 4.5e-5 else ("Moderate" if no2_val < 7.5e-5 else "High")
            clean_no2 = round(no2_val * 1e5, 2)
            sat_date = prod["ContentDate"]["Start"][:10]
            result = {
                "city": CITY_NAME,
                "lat": LAT,
                "lon": LON,
                "s5p_no2": clean_no2,
                "aqi_space": status,
                "satellite_date": sat_date,
                "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                "signature": generate_signature(CITY_NAME, sat_date, clean_no2, status)
            }
            break

    if result is None:
        sat_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        result = {
            "city": CITY_NAME,
            "lat": LAT,
            "lon": LON,
            "s5p_no2": 0.0,
            "aqi_space": "Cloudy",
            "satellite_date": sat_date,
            "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "signature": generate_signature(CITY_NAME, sat_date, 0.0, "Cloudy")
        }

    with open("satellite_data.json", "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)

    csv_file = "history_smolyan.csv"
    file_exists = os.path.isfile(csv_file)

    with open(csv_file, mode="a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if not file_exists:
            writer.writerow(["Updated_At_UTC", "Satellite_Date", "City", "NO2_e5_mol_m2", "AQI_Space", "SHA256_Signature"])
        writer.writerow([
            result["updated_at"],
            result["satellite_date"],
            result["city"],
            result["s5p_no2"],
            result["aqi_space"],
            result["signature"]
        ])

    print("Готово! Записани данни за Смолян:", result)
