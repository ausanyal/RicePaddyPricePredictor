"""
Domain-specific NLP & Regex Parser for Indian Basmati WhatsApp Market Dispatches
(e.g., INTERNATIONAL SMS SERVICE, Naya Bazar / Karnal / Western UP arthiya feeds).

Extracts:
1. Structured Mandi Paddy records (Combine vs Hath, Min/Max/Modal, Arrival Bags, Mandi Location).
2. Ex-Mill & Wholesale Rice quotes and confirmed Exporter Deals ("KE VYAPAR HUYE") across Sella, Golden Sella, Steam, Raw.
3. Macro FX (USD/INR), Policy (AIREA / IREF), and Weather / Mandi Closure events.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any, Dict, List, Optional, Tuple


# Canonical Mandi Directory with State, Sub-Region, Coordinates, and Approximate Road Distance (km)
# to the 4 major Western UP Milling Clusters:
#   - aligarh: Aligarh / Khair / Hathras cluster
#   - bulandshahr: Ghaziabad / Hapur / Bulandshahr / Jahangirabad cluster
#   - mathura: Mathura / Kosi Kalan / Agra cluster
#   - bareilly: Bareilly / Sambhal / Chandausi / Shahjahanpur cluster
MANDI_DIRECTORY: Dict[str, Dict[str, Any]] = {
    # --- WESTERN UP CORE MANDIS ---
    "KHAIR": {
        "name": "Khair Mandi", "district": "Aligarh", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 27.9422, "lon": 77.8423,
        "dist_km": {"aligarh": 24, "bulandshahr": 58, "mathura": 68, "bareilly": 195},
        "aliases": ["KHAIR MANDI", "खैर मंडी"],
    },
    "ALIGARH": {
        "name": "Aligarh Mandi", "district": "Aligarh", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 27.8974, "lon": 78.0880,
        "dist_km": {"aligarh": 8, "bulandshahr": 68, "mathura": 65, "bareilly": 172},
        "aliases": ["ALIGARH MANDI", "अलीगढ़ मंडी"],
    },
    "HATHRAS": {
        "name": "Hathras Mandi", "district": "Hathras", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 27.5950, "lon": 78.0520,
        "dist_km": {"aligarh": 36, "bulandshahr": 104, "mathura": 44, "bareilly": 190},
        "aliases": ["HATHRAS MANDI", "HAATHRAS", "HAATHRAS APMC", "हाथरस मंडी"],
    },
    "CHARRA": {
        "name": "Charra Mandi", "district": "Aligarh", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 27.9380, "lon": 78.4040,
        "dist_km": {"aligarh": 38, "bulandshahr": 86, "mathura": 98, "bareilly": 138},
        "aliases": ["CHARRA MANDI", "CHHARRA", "CHHRRA", "छर्रा मंडी"],
    },
    "ATRAULI": {
        "name": "Atrauli Mandi", "district": "Aligarh", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 28.0310, "lon": 78.2850,
        "dist_km": {"aligarh": 28, "bulandshahr": 72, "mathura": 92, "bareilly": 145},
        "aliases": ["ATROULI", "ATRAULI", "अतरौली"],
    },
    "BULANDSHAHR": {
        "name": "Bulandshahr Mandi", "district": "Bulandshahr", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 28.4070, "lon": 77.8498,
        "dist_km": {"aligarh": 68, "bulandshahr": 8, "mathura": 125, "bareilly": 182},
        "aliases": ["BULENDSAHAR", "BULANDSHAHR", "BULANDSAHAR", "SIYANA APMC", "SIYANA", "AURANGABAD MANDI", "बुलंदशहर"],
    },
    "JAHANGIRABAD": {
        "name": "Jahangirabad Mandi", "district": "Bulandshahr", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 28.4180, "lon": 78.1030,
        "dist_km": {"aligarh": 64, "bulandshahr": 28, "mathura": 130, "bareilly": 155},
        "aliases": ["JAHANGIRABAD", "जहांगीराबाद"],
    },
    "DIBAI": {
        "name": "Dibai Mandi", "district": "Bulandshahr", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 28.2100, "lon": 78.2680,
        "dist_km": {"aligarh": 42, "bulandshahr": 52, "mathura": 108, "bareilly": 132},
        "aliases": ["DIBAI", "डिबाई"],
    },
    "KHURJA": {
        "name": "Khurja Mandi", "district": "Bulandshahr", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 28.2510, "lon": 77.8550,
        "dist_km": {"aligarh": 48, "bulandshahr": 20, "mathura": 105, "bareilly": 188},
        "aliases": ["KHURJA", "खुर्जा"],
    },
    "HAPUR": {
        "name": "Hapur Mandi", "district": "Hapur", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 28.7306, "lon": 77.7759,
        "dist_km": {"aligarh": 108, "bulandshahr": 38, "mathura": 160, "bareilly": 195},
        "aliases": ["HAPUR", "हापुड़"],
    },
    "GARHMUKTESHWAR": {
        "name": "Garhmukteshwar Mandi", "district": "Hapur", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 28.7890, "lon": 78.0990,
        "dist_km": {"aligarh": 115, "bulandshahr": 56, "mathura": 175, "bareilly": 162},
        "aliases": ["GARHMUKTESHWAR", "गढ़मुक्तेश्वर"],
    },
    "MATHURA": {
        "name": "Mathura Mandi", "district": "Mathura", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 27.4924, "lon": 77.6737,
        "dist_km": {"aligarh": 65, "bulandshahr": 125, "mathura": 8, "bareilly": 225},
        "aliases": ["MATHURA", "GOVERDHAN", "GOVARDHAN", "मथुरा"],
    },
    "KOSI_KALAN": {
        "name": "Kosi Kalan Mandi", "district": "Mathura", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 27.7950, "lon": 77.4410,
        "dist_km": {"aligarh": 74, "bulandshahr": 102, "mathura": 42, "bareilly": 248},
        "aliases": ["KOSHI", "KOSI", "कोशी कलां"],
    },
    "ETAH": {
        "name": "Etah Mandi", "district": "Etah", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 27.5580, "lon": 78.6620,
        "dist_km": {"aligarh": 70, "bulandshahr": 135, "mathura": 108, "bareilly": 128},
        "aliases": ["ETAH MANDI", "ETAH APMC", "एटा मंडी"],
    },
    "KASGANJ": {
        "name": "Kasganj Mandi", "district": "Kasganj", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 27.8085, "lon": 78.6458,
        "dist_km": {"aligarh": 58, "bulandshahr": 115, "mathura": 104, "bareilly": 108},
        "aliases": ["KASGANJ", "KASGANJ MANDI", "KASGANJ APMC", "कासगंज", "कासगंज मंडी"],
    },
    "SAMBHAL": {
        "name": "Sambhal Mandi", "district": "Sambhal", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 28.5850, "lon": 78.5700,
        "dist_km": {"aligarh": 98, "bulandshahr": 84, "mathura": 164, "bareilly": 96},
        "aliases": ["SAMBHAL", "संभल"],
    },
    "CHANDAUSI": {
        "name": "Chandausi Mandi", "district": "Sambhal", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 28.4520, "lon": 78.7800,
        "dist_km": {"aligarh": 96, "bulandshahr": 98, "mathura": 162, "bareilly": 72},
        "aliases": ["CHANDAUSI", "चंदौसी"],
    },
    "BAHJOI": {
        "name": "Bahjoi Mandi", "district": "Sambhal", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 28.3950, "lon": 78.6250,
        "dist_km": {"aligarh": 78, "bulandshahr": 88, "mathura": 142, "bareilly": 88},
        "aliases": ["BAHJOI", "BHEHJOI", "BHEHJOI APMC", "बहजोई"],
    },
    "HASANPUR": {
        "name": "Hasanpur Mandi", "district": "Amroha", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 28.7230, "lon": 78.2830,
        "dist_km": {"aligarh": 105, "bulandshahr": 64, "mathura": 170, "bareilly": 128},
        "aliases": ["HASANPUR", "हसनपुर"],
    },
    "BAREILLY": {
        "name": "Bareilly Mandi", "district": "Bareilly", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 28.3670, "lon": 79.4304,
        "dist_km": {"aligarh": 172, "bulandshahr": 182, "mathura": 225, "bareilly": 8},
        "aliases": ["BAREILLY", "बरेली"],
    },
    "BILASPUR_UP": {
        "name": "Bilaspur Mandi (Rampur)", "district": "Rampur", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 28.8870, "lon": 79.2660,
        "dist_km": {"aligarh": 180, "bulandshahr": 165, "mathura": 240, "bareilly": 62},
        "aliases": ["BILASPUR MANDI-UP", "BILASPUR MANDI (UP)", "बिलासपुर मंडी उत्तरप्रदेश"],
    },
    "MILAK": {
        "name": "Milak Mandi", "district": "Rampur", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 28.6150, "lon": 79.1880,
        "dist_km": {"aligarh": 158, "bulandshahr": 155, "mathura": 215, "bareilly": 35},
        "aliases": ["MILAK", "मिलक"],
    },
    "SHAHJAHANPUR": {
        "name": "Shahjahanpur Mandi", "district": "Shahjahanpur", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 27.8815, "lon": 79.9110,
        "dist_km": {"aligarh": 218, "bulandshahr": 245, "mathura": 265, "bareilly": 78},
        "aliases": ["SHAHJHANPUR", "SHAHJAHANPUR", "शाहजहांपुर"],
    },
    "ALLAGANJ": {
        "name": "Allaganj Mandi", "district": "Shahjahanpur", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 27.5510, "lon": 79.6830,
        "dist_km": {"aligarh": 185, "bulandshahr": 225, "mathura": 220, "bareilly": 105},
        "aliases": ["ALLAGANJ", "अल्लागंज"],
    },
    "UJHANI": {
        "name": "Ujhani Mandi", "district": "Budaun", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 28.0050, "lon": 79.0050,
        "dist_km": {"aligarh": 105, "bulandshahr": 135, "mathura": 155, "bareilly": 62},
        "aliases": ["UJHANI", "WAZIRGANJ", "WAZIRGANJ APMC", "उझानी", "वजीरगंज"],
    },
    "BHARTHANA": {
        "name": "Bharthana Mandi", "district": "Etawah", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 26.7525, "lon": 79.2289,
        "dist_km": {"aligarh": 172, "bulandshahr": 238, "mathura": 176, "bareilly": 185},
        "aliases": ["BHARTHANA", "BHARTHNA", "BHARTHNA APMC", "BHARTHANA MANDI", "BARTHANA", "भरथना", "भरथना मंडी"],
    },
    "JASWANTNAGAR": {
        "name": "Jaswantnagar Mandi", "district": "Etawah", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 26.8820, "lon": 78.8950,
        "dist_km": {"aligarh": 148, "bulandshahr": 215, "mathura": 150, "bareilly": 195},
        "aliases": ["JASHWANAGAR", "JASWANTNAGAR", "JASBANTNAGAR", "JASHBANTNAGAR", "JASWANTNAGR", "जसवंतनगर"],
    },
    "ETAWAH": {
        "name": "Etawah Mandi", "district": "Etawah", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 26.7856, "lon": 79.0150,
        "dist_km": {"aligarh": 156, "bulandshahr": 222, "mathura": 160, "bareilly": 188},
        "aliases": ["ETAWAH", "ETAWAH APMC", "ETAWAH MANDI", "ETWAH", "इटावा", "इटावा मंडी"],
    },
    "AURAIYA": {
        "name": "Auraiya / Bidhuna Mandi", "district": "Auraiya", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 26.4636, "lon": 79.5092,
        "dist_km": {"aligarh": 212, "bulandshahr": 278, "mathura": 216, "bareilly": 220},
        "aliases": ["AURAIYA", "AURAIYA APMC", "AURAIYA MANDI", "BIDHUNA", "ACHHALDA", "BABARPUR", "औरैया", "बिधूना"],
    },
    "CHHIBRAMAU": {
        "name": "Chhibramau Mandi", "district": "Kannauj", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 27.1510, "lon": 79.5050,
        "dist_km": {"aligarh": 155, "bulandshahr": 220, "mathura": 185, "bareilly": 145},
        "aliases": ["CHHIBRAMAU"],
    },
    "MOTH": {
        "name": "Moth Mandi", "district": "Jhansi", "state": "UP", "region": "UP Bundelkhand",
        "is_western_up": 1, "lat": 25.7210, "lon": 78.9430,
        "dist_km": {"aligarh": 238, "bulandshahr": 304, "mathura": 228, "bareilly": 285},
        "aliases": ["MOTH MANDI", "MOTH APMC", "MOTH", "मोठ मंडी", "मोठ"],
    },
    "CHIRGAON": {
        "name": "Chirgaon Mandi", "district": "Jhansi", "state": "UP", "region": "UP Bundelkhand",
        "is_western_up": 1, "lat": 25.5760, "lon": 78.8180,
        "dist_km": {"aligarh": 252, "bulandshahr": 318, "mathura": 242, "bareilly": 298},
        "aliases": ["CHIRGAON MANDI", "CHIRGAON", "CHIRAGON", "चिरगांव मंडी", "चिरगांव"],
    },
    "JALAUN": {
        "name": "Jalaun / Orai Belt", "district": "Jalaun", "state": "UP", "region": "UP Bundelkhand",
        "is_western_up": 1, "lat": 26.1450, "lon": 79.3350,
        "dist_km": {"aligarh": 265, "bulandshahr": 330, "mathura": 255, "bareilly": 310},
        "aliases": ["JALAUN", "JALUAN", "ORAI", "BABERU", "RAJAPUR", "KARVI", "KARWI", "SAMTHAR"],
    },
    "MAINPURI": {
        "name": "Mainpuri Mandi", "district": "Mainpuri", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 27.2352, "lon": 79.0277,
        "dist_km": {"aligarh": 138, "bulandshahr": 205, "mathura": 160, "bareilly": 155},
        "aliases": ["MAINPURI", "MAINPURI MANDI", "GHIRAUR APMC", "GHIRAUR", "GHIROR", "मैनपुरी", "मैनपुरी मंडी"],
    },
    "SAHARANPUR": {
        "name": "Saharanpur Mandi", "district": "Saharanpur", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 29.9680, "lon": 77.5552,
        "dist_km": {"aligarh": 275, "bulandshahr": 205, "mathura": 320, "bareilly": 305},
        "aliases": ["SAHARANPUR", "SAHARANPUR MANDI", "GANGOH", "सहारनपुर", "सहारनपुर मंडी"],
    },
    "SHAMLI": {
        "name": "Shamli Mandi", "district": "Shamli", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 29.4493, "lon": 77.3128,
        "dist_km": {"aligarh": 220, "bulandshahr": 150, "mathura": 255, "bareilly": 280},
        "aliases": ["SHAMLI", "SHAMLI MANDI", "शामली", "शामली मंडी"],
    },
    "MUZAFFARNAGAR": {
        "name": "Muzaffarnagar Mandi", "district": "Muzaffarnagar", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 29.4727, "lon": 77.7085,
        "dist_km": {"aligarh": 210, "bulandshahr": 142, "mathura": 260, "bareilly": 245},
        "aliases": ["MUZAFFARNAGAR", "MUZAFFAR NAGAR", "MUZAFFARNAGAR MANDI", "मुजफ्फरनगर", "मुज़फ़्फ़रनगर"],
    },
    "MEERUT": {
        "name": "Meerut Mandi", "district": "Meerut", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 28.9845, "lon": 77.7064,
        "dist_km": {"aligarh": 148, "bulandshahr": 78, "mathura": 195, "bareilly": 215},
        "aliases": ["MEERUT", "MEERUT MANDI", "मेरठ", "मेरठ मंडी"],
    },
    "PILIBHIT": {
        "name": "Pilibhit Mandi", "district": "Pilibhit", "state": "UP", "region": "Western UP",
        "is_western_up": 1, "lat": 28.6312, "lon": 79.8044,
        "dist_km": {"aligarh": 225, "bulandshahr": 230, "mathura": 285, "bareilly": 54},
        "aliases": ["PILIBHIT", "PILIBHIT MANDI", "पीलीभीत", "पीलीभीत मंडी"],
    },

    # --- BELLWETHER LEAD-LAG MANDIS (DELHI / HARYANA / PUNJAB / RJ / MP) ---
    "NARELA": {
        "name": "Narela Mandi", "district": "North Delhi", "state": "DL", "region": "Delhi NCR",
        "is_western_up": 0, "lat": 28.8530, "lon": 77.0930,
        "dist_km": {"aligarh": 168, "bulandshahr": 105, "mathura": 190, "bareilly": 285},
        "aliases": ["NARELA MANDI", "नरेला मंडी"],
    },
    "NAJAFGARH": {
        "name": "Najafgarh Mandi", "district": "SW Delhi", "state": "DL", "region": "Delhi NCR",
        "is_western_up": 0, "lat": 28.6090, "lon": 76.9798,
        "dist_km": {"aligarh": 162, "bulandshahr": 102, "mathura": 165, "bareilly": 280},
        "aliases": ["NAJAFGARH MANDI", "नजफगढ़ मंडी"],
    },
    "KARNAL": {
        "name": "Karnal Mandi", "district": "Karnal", "state": "HR", "region": "Haryana Belt",
        "is_western_up": 0, "lat": 29.6857, "lon": 76.9905,
        "dist_km": {"aligarh": 245, "bulandshahr": 178, "mathura": 275, "bareilly": 310},
        "aliases": ["KARNAL MANDI", "करनाल मंडी"],
    },
    "TARAORI": {
        "name": "Taraori Mandi", "district": "Karnal", "state": "HR", "region": "Haryana Belt",
        "is_western_up": 0, "lat": 29.7870, "lon": 76.9350,
        "dist_km": {"aligarh": 258, "bulandshahr": 190, "mathura": 288, "bareilly": 322},
        "aliases": ["TARAORI MANDI", "तरावड़ी मंडी", "GHARUNDA", "घरौंडा"],
    },
    "KAITHAL": {
        "name": "Kaithal Mandi", "district": "Kaithal", "state": "HR", "region": "Haryana Belt",
        "is_western_up": 0, "lat": 29.8015, "lon": 76.3996,
        "dist_km": {"aligarh": 295, "bulandshahr": 230, "mathura": 315, "bareilly": 365},
        "aliases": ["KAITHAL MANDI", "कैथल मंडी", "PUNDRI"],
    },
    "SONIPAT": {
        "name": "Sonipat / Samalkha / Ganaur", "district": "Sonipat", "state": "HR", "region": "Haryana Belt",
        "is_western_up": 0, "lat": 28.9931, "lon": 77.0151,
        "dist_km": {"aligarh": 182, "bulandshahr": 115, "mathura": 208, "bareilly": 285},
        "aliases": ["SONIPAT", "SAMALKHA", "GANNAUR", "GANAUR", "PANIPAT", "KHARKHODA", "GOHANA", "ROHTAK", "JHAJJAR"],
    },
    "PALWAL": {
        "name": "Palwal / Hodal Mandi", "district": "Palwal", "state": "HR", "region": "Haryana NCR",
        "is_western_up": 0, "lat": 28.1487, "lon": 77.3320,
        "dist_km": {"aligarh": 85, "bulandshahr": 82, "mathura": 68, "bareilly": 252},
        "aliases": ["PALWAL", "HODAL"],
    },
    "TOHANA": {
        "name": "Tohana / Fatehabad / Sirsa", "district": "Fatehabad", "state": "HR", "region": "Haryana Belt",
        "is_western_up": 0, "lat": 29.7040, "lon": 75.9040,
        "dist_km": {"aligarh": 335, "bulandshahr": 275, "mathura": 345, "bareilly": 415},
        "aliases": ["TOHANA", "FATEHABAD", "RATIA", "SIRSA", "NARWANA", "JULANA", "LADWA", "RADAUR", "ISMAILABAD"],
    },
    "AMRITSAR": {
        "name": "Amritsar / Tarn Taran / Batala", "district": "Amritsar", "state": "PB", "region": "Punjab Belt",
        "is_western_up": 0, "lat": 31.6340, "lon": 74.8723,
        "dist_km": {"aligarh": 575, "bulandshahr": 510, "mathura": 595, "bareilly": 635},
        "aliases": ["AMRITSAR", "TARN-TARAN", "TARN TARAN", "BATALA", "NABHA", "PATRAN", "FAZILKA", "RAJPURA", "KOTKAPURA", "BUDHLADA", "BUDHLAUDA", "FATEHGARH CHURIAN", "PHAGWARA", "KHANAURI"],
    },
    "BUNDI": {
        "name": "Bundi / Kota Mandi", "district": "Bundi", "state": "RJ", "region": "Rajasthan Belt",
        "is_western_up": 0, "lat": 25.4305, "lon": 75.6499,
        "dist_km": {"aligarh": 395, "bulandshahr": 455, "mathura": 335, "bareilly": 545},
        "aliases": ["BUNDI", "KOTA MANDI"],
    },
    "DABRA": {
        "name": "Dabra / Sheopur / MP Belt", "district": "Gwalior", "state": "MP", "region": "MP Belt",
        "is_western_up": 0, "lat": 25.8850, "lon": 78.3340,
        "dist_km": {"aligarh": 235, "bulandshahr": 295, "mathura": 175, "bareilly": 340},
        "aliases": ["DABRA", "SHEOPUR", "VIDISHA", "ASHOKNAGAR"],
    },
}

KNOWN_BUYERS = [
    "SUPPLE TEK", "CHAMANLAL SETIA", "KRBL", "LT FOOD", "GRM", "DD INTERNATIONAL",
    "OLAM", "SHIVSHAKTI", "STAR RICE LAND", "INDO ARAB", "INDO (IAGS)", "ACJK",
    "ALGAYAS", "EBRO", "TANNA", "LONGULF", "SUNSTAR", "PK OVERSEAS", "BANSAL FINE FOOD",
    "PUNJAB RICE LAND", "BHARAT CEREALS", "BHOLENATH", "JAGDAMBA", "LEKH NARENDRA",
]


def _parse_dmy(d: int, mo: int, y: int) -> Optional[str]:
    if y < 100:
        y += 2000
    if mo > 12 and 1 <= d <= 12:
        d, mo = mo, d
    try:
        return dt.date(y, mo, d).isoformat()
    except ValueError:
        return None


def parse_whatsapp_date(ts_date: str, body: str) -> str:
    """Resolve ISO YYYY-MM-DD date from DATED header or WhatsApp message timestamp."""
    m = re.search(r"DATED[-:\s]*(\d{1,2})[/\-]+(\d{1,2})[/\-]+(\d{2,4})", body, re.I)
    if m:
        parsed = _parse_dmy(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if parsed:
            return parsed
    parts = re.split(r"[/\-]", ts_date.strip())
    if len(parts) == 3:
        parsed = _parse_dmy(int(parts[0]), int(parts[1]), int(parts[2]))
        if parsed:
            return parsed
    return dt.date.today().isoformat()


def match_mandi(header_text: str) -> Optional[Tuple[str, Dict[str, Any]]]:
    hu = header_text.upper()
    # Guard against Bilaspur CG
    if "BILASPUR" in hu and ("CG" in hu or "CHHATTISGARH" in hu):
        return None
    for code, meta in MANDI_DIRECTORY.items():
        for alias in meta["aliases"]:
            if alias.upper() in hu:
                return code, meta
    # Match bare mandi key names (e.g., Agmarknet market="Khair" without "MANDI" suffix)
    for code, meta in MANDI_DIRECTORY.items():
        if code == "BILASPUR_UP":
            if re.search(r"\bBILASPUR\b", hu) and (re.search(r"\bUP\b", hu) or "UTTAR" in hu):
                return code, meta
            continue
        code_pat = r"\b" + re.escape(code.replace("_", " ")) + r"\b"
        if re.search(code_pat, hu):
            return code, meta
    # Fallback generic UP check
    if any(k in hu for k in ["MANDI-UP", "MANDI (UP)", "UTTARPARDESH", "UTTAR PRADESH", "उत्तरप्रदेश"]):
        clean_name = re.sub(r"\{.*?\}", "", header_text).replace("*", "").strip().title()
        return "UP_OTHER", {
            "name": clean_name or "Western UP Mandi",
            "district": "Western UP",
            "state": "UP",
            "region": "Western UP",
            "is_western_up": 1,
            "lat": 28.05,
            "lon": 78.15,
            "dist_km": {"aligarh": 45, "bulandshahr": 60, "mathura": 75, "bareilly": 120},
        }
    return None


def extract_arrival_bags(lines: List[str]) -> Optional[int]:
    for ln in lines:
        lu = ln.upper()
        if "ARRIVAL" in lu or "BAGS" in lu:
            if "LAKH" in lu:
                nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", lu)]
                if nums:
                    return int(nums[-1] * 100000)
            # Patterns like "75/80000 BAGS", "25-30000 BAGS", "40000 BAGS", "5000/6000 BAGS"
            m = re.search(r"(\d[\d/\-\.\s]*?)\s*BAGS", lu)
            if m:
                nums = [int(x) for x in re.findall(r"\d+", m.group(1))]
                if nums:
                    val = nums[-1]
                    if val < 500:
                        val *= 1000
                    return val
    return None


def extract_price_delta(text: str) -> float:
    # Strip 4-5 digit price/variety ranges (e.g., 4400-4550, 9500-10200, 1718-1885, 4300-(4400), 4700+5095)
    cleaned = re.sub(r"\b\d{4,5}\s*[-–/+]\s*\(?\s*\d{4,5}\s*\)?\b", " ", text)
    # Strip ISO YYYY-MM-DD / YYYY/MM/DD dates, DD-MM-YYYY dates, alpha-numeric tokens (e.g., DP-1401),
    # percentage ranges / percentages (e.g., 12-14%, 14.5-16.5%, 15%), and arrival bag ranges
    cleaned = re.sub(r"\b\d{4}[-/]\d{1,2}[-/]\d{1,2}\b", " ", cleaned)
    cleaned = re.sub(r"\b\d{1,2}[-/]\d{1,2}[-/]\d{2,4}\b", " ", cleaned)
    cleaned = re.sub(r"\b[A-Z]+-\d+\b", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"\b\d+(?:\.\d+)?\s*[-–/]\s*\d+(?:\.\d+)?\s*%", " ", cleaned)
    cleaned = re.sub(r"\b\d+(?:\.\d+)?\s*%", " ", cleaned)
    cleaned = re.sub(
        r"\b\d+(?:\.\d+)?\s*[-–/]\s*\d+(?:\.\d+)?\s*(?:MT|TONS?|KG|QTL|BAGS?)\b",
        " ",
        cleaned,
        flags=re.I,
    )
    cleaned = re.sub(r"\b\d+(?:\s*[-–/]\s*\d+)?\s*BAGS\b", " ", cleaned, flags=re.I)
    m = re.search(r"([+\-])[\s(]*([+\-]?\d{1,3})(?!\d)\s*\)?", cleaned)
    if m:
        sign = -1.0 if m.group(1) == "-" or m.group(2).startswith("-") else 1.0
        val = abs(float(m.group(2)))
        if val == 0.0:
            return 0.0
        return sign * val if val <= 500 else 0.0
    return 0.0


_NON_HEADER_TOKENS = (
    "1718", "1121", "1509", "1401", "1847", "1885", "1692",
    "RH10", "SARBATI", "SHARBATI", "SUGANDHA", "TAJ",
    "SELA", "SELLA", "STEAM", "ARRIVAL", "AMERIVAL", "BAGS",
    "BOLI", "RATE-", "CONTACT FOR", "SMS SERVICE", "DATED",
    "FORWARDED", "PESTICIDE", "VYAPAR", "QUANTITY", "KETT",
)


def _detect_mandi_header_line(ln: str) -> Optional[Tuple[str, Dict[str, Any]]]:
    # Strip trailing Hindi curly-brace glosses like "{खैर मंडी उत्तरप्रदेश}" before token/length checks
    base_ln = re.sub(r"\{[^\}]*\}", "", ln.strip()).strip() or ln.strip()
    lu = base_ln.upper().strip()
    if not lu or len(lu) > 95:
        return None
    if any(tok in lu for tok in _NON_HEADER_TOKENS):
        return None
    m_star = re.search(r"\*([^\*\n]{3,65})\*", ln)
    if m_star:
        matched = match_mandi(m_star.group(1).strip())
        if matched:
            return matched
    if any(k in lu for k in ("MANDI", "APMC", "मंडी")) or any(k in ln for k in ("मंडी",)):
        matched = match_mandi(base_ln) or match_mandi(ln)
        if matched:
            return matched
    return None


def _normalize_ocr_digits_in_price_span(s: str) -> str:
    """Fix common OCR lookalikes (O->0, l/I->1) strictly inside 4-digit price spans."""
    return re.sub(
        r"(?<=\d)[OoIl](?=\d)|(?<=\b[3-6])[OoIl]{2,3}\b",
        lambda m: m.group(0).translate(str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1"})),
        s,
    )


def _extract_paddy_from_section(
    sec_lines: List[str],
    sec_upper: str,
    iso_date: str,
    mandi_code: str,
    mandi_meta: Dict[str, Any],
    source_tag: str,
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    arr_bags = extract_arrival_bags(sec_lines)
    for idx, ln in enumerate(sec_lines):
        lu = ln.upper()
        for var in ("1718", "1121", "1509", "1401", "1847", "1885"):
            if not re.search(r"\b" + var + r"\b", lu):
                continue
            if not any(k in lu for k in ("PADDY", "COMBINED", "HATH", "COM")):
                continue
            if any(k in lu for k in ("COMBINED", " COM ", "HATH+COMBINED")) or lu.endswith("COM"):
                htype = "COMBINED"
            elif "HATH" in lu:
                htype = "HATH"
            else:
                htype = "COMBINED" if mandi_meta["state"] in ("PB", "RJ", "MP") else "HATH"

            probe = ln
            if not re.search(r"\b[2-6]\d{3}\b", ln) and idx + 1 < len(sec_lines):
                nxt = sec_lines[idx + 1]
                if not any(other in nxt for other in ("1718", "1121", "1509", "1401", "1847", "1885")):
                    probe = ln + " " + nxt

            cleaned_probe = _normalize_ocr_digits_in_price_span(probe)
            cleaned_probe = re.sub(r"\(\s*20\d{2}\s*\)", " ", cleaned_probe)
            cleaned_probe = re.sub(r"\b(1718|1121|1509|1401|1847|1885|1692|202\d|203\d)\b", " ", cleaned_probe)
            cleaned_probe = re.sub(r"\d+\s*BAGS.*", "", cleaned_probe, flags=re.I)
            prices = [int(p) for p in re.findall(r"\b([2-6]\d{3})\b", cleaned_probe)]
            if not prices:
                continue
            p_min = float(min(prices))
            p_max = float(max(prices))
            if p_max - p_min > 1200:
                p_min = p_max - 300.0
            p_modal = round(p_min * 0.38 + p_max * 0.62, 1)
            delta = extract_price_delta(probe)
            out.append({
                "quote_date": iso_date,
                "mandi_code": mandi_code,
                "mandi_name": mandi_meta["name"],
                "state": mandi_meta["state"],
                "region": mandi_meta["region"],
                "is_western_up": mandi_meta["is_western_up"],
                "variety": var,
                "harvest_type": htype,
                "crop_age": "OLD" if "OLD" in lu else "NEW",
                "min_price": p_min,
                "max_price": p_max,
                "modal_price": p_modal,
                "price_change": delta,
                "arrival_bags": arr_bags,
                "quality_note": "EU-Pass / Pesticide Free" if "EU" in sec_upper else ("Organic" if "ORGANIC" in lu else "FAQ Standard"),
                "source": source_tag,
            })
    return out


def parse_whatsapp_corpus(raw_text: str, source_tag: str = "whatsapp_export") -> Dict[str, List[Dict[str, Any]]]:
    """
    Parse full WhatsApp export, multi-message forwarded copy-paste (with or without *asterisks*),
    or OCR text from WhatsApp screenshots into:
      - paddy_quotes
      - rice_quotes
      - market_events
    """
    raw_text = raw_text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    # Match Android 12h, Android 24h (with optional seconds), and iOS bracketed [DD/MM/YY, HH:MM:SS AM/PM] headers
    header_pat = re.compile(
        r"^[\ufeff\u200e\u200f]*"
        r"(?:"
        r"\[(\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4}),\s*(\d{1,2}:\d{2}(?::\d{2})?(?:[\s\u202f\xa0]*[ap]m)?)\]\s*([^:\n]+):"
        r"|"
        r"(\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4}),\s*(\d{1,2}:\d{2}(?::\d{2})?(?:[\s\u202f\xa0]*[ap]m)?)\s*-\s*([^:\n]+):"
        r")\s*",
        re.M | re.I,
    )
    hdr_matches = list(header_pat.finditer(raw_text))
    matches: List[Tuple[str, str, str, str]] = []
    for idx, hm in enumerate(hdr_matches):
        ts_date = (hm.group(1) or hm.group(4) or "").strip()
        ts_time = (hm.group(2) or hm.group(5) or "").strip()
        sender = (hm.group(3) or hm.group(6) or "").strip()
        start_pos = hm.end()
        end_pos = hdr_matches[idx + 1].start() if idx + 1 < len(hdr_matches) else len(raw_text)
        body = raw_text[start_pos:end_pos].strip()
        matches.append((ts_date, ts_time, sender, body))

    # If user pasted forwarded broker message(s) or OCR'd screenshots without [DD/MM/YY] chat headers,
    # split multi-message blocks cleanly on "Forwarded" or "INTERNATIONAL SMS SERVICE" markers.
    if not matches and raw_text.strip():
        today_str = dt.date.today().strftime("%d/%m/%Y")
        chunks = re.split(
            r"(?im)^(?=(?:[^\w\n]*Forwarded\b|\*?INTERNATIONAL\s+SMS\s+SERVICE\*?))",
            raw_text.strip(),
        )
        carry_ts = today_str
        for ch in chunks:
            ch_s = ch.strip()
            if not ch_s:
                continue
            m_dt = re.search(r"DATED[-:\s]*(\d{1,2}[/\-]+\d{1,2}[/\-]+\d{2,4})", ch_s, re.I)
            if m_dt:
                carry_ts = re.sub(r"[/\-]+", "/", m_dt.group(1))
            matches.append((carry_ts, "12:00 pm", "Manual Broker Drop", ch_s))
        if not matches:
            matches = [(today_str, "12:00 pm", "Manual Broker Drop", raw_text)]

    paddy_quotes: List[Dict[str, Any]] = []
    rice_quotes: List[Dict[str, Any]] = []
    market_events: List[Dict[str, Any]] = []

    for ts_date, ts_time, sender, body in matches:
        if "<Media omitted>" in body or "file attached" in body or "This message was deleted" in body:
            continue
        iso_date = parse_whatsapp_date(ts_date, body)
        lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
        body_upper = body.upper()

        # 1. Check FX / Rupee Flash
        if "RUPEE" in body_upper and ("DOLLAR" in body_upper or "CLOSING" in body_upper or "HOVERED" in body_upper or "LOW" in body_upper):
            rates = [float(x) for x in re.findall(r"\b(8[3-9]\.\d{1,4}|9[0-9]\.\d{1,4})\b", body)]
            fx_val = rates[-1] if rates else None
            headline = next((ln.strip("* ") for ln in lines if "RUPEE" in ln.upper()), "INR/USD Currency Update")
            market_events.append({
                "event_date": iso_date,
                "category": "FX_INR_USD",
                "headline": headline[:180],
                "fx_rate": fx_val,
                "sentiment": 0.35 if fx_val and fx_val >= 92.5 else 0.0,
                "raw_excerpt": " | ".join(lines[:5])[:300],
            })
            continue

        # 2. Check Mandi Closure / Weather Alert
        if "CLOSE DUE TO" in body_upper or "WEATHER" in body_upper:
            market_events.append({
                "event_date": iso_date,
                "category": "MANDI_LOGISTICS",
                "headline": " — ".join(lines[:3])[:180],
                "fx_rate": None,
                "sentiment": 0.2 if "CLOSE" in body_upper else 0.0,
                "raw_excerpt": " | ".join(lines[:5])[:300],
            })

        # 3. Check Mandi Paddy Dispatch (supports *asterisk* headers, un-asterisked UI/OCR headers, and multi-mandi pastes)
        sections: List[Tuple[str, Dict[str, Any], List[str]]] = []
        cur_mandi: Optional[Tuple[str, Dict[str, Any]]] = None
        cur_lines: List[str] = []
        for ln in lines:
            lu_line = ln.upper()
            # Message boundary markers close any open mandi section so quotes never bleed across stitched screenshots
            if any(b_tok in lu_line for b_tok in ("INTERNATIONAL SMS", "CONTACT FOR WHATSAPP", "FORWARDED")):
                if cur_mandi is not None and cur_lines:
                    sections.append((cur_mandi[0], cur_mandi[1], cur_lines))
                cur_mandi = None
                cur_lines = []
                continue
            hdr_hit = _detect_mandi_header_line(ln)
            if hdr_hit is not None:
                if cur_mandi is not None and cur_lines:
                    sections.append((cur_mandi[0], cur_mandi[1], cur_lines))
                cur_mandi = hdr_hit
                cur_lines = []
            elif cur_mandi is not None:
                cur_lines.append(ln)
        if cur_mandi is not None and cur_lines:
            sections.append((cur_mandi[0], cur_mandi[1], cur_lines))

        if not sections:
            m_hdr = re.search(r"\*([^\*\n]*MANDI[^\*\n]*)\*", body, re.I)
            if not m_hdr:
                m_alt = re.search(r"\*([A-Z\s]+?\((?:UTTARPARDESH|UTTAR PRADESH|UP|HARYANA|PUNJAB|MP)\))\*", body, re.I)
                if m_alt and any(k in body_upper for k in ("PADDY", "COMBINED", "HATH")):
                    m_hdr = m_alt
            if not m_hdr and any(k in body_upper for k in ("PADDY", "COMBINED", "HATH")):
                for m_cand in re.finditer(r"\*([^\*\n]{3,55})\*", body):
                    if match_mandi(m_cand.group(1)):
                        m_hdr = m_cand
                        break
            if m_hdr:
                matched = match_mandi(m_hdr.group(1).strip())
                if matched:
                    sections.append((matched[0], matched[1], lines))

        if sections:
            for m_code, m_meta, sec_lns in sections:
                sec_dt = parse_whatsapp_date(ts_date, "\n".join(sec_lns)) if any("DATED" in x.upper() for x in sec_lns) else iso_date
                paddy_quotes.extend(
                    _extract_paddy_from_section(
                        sec_lns,
                        "\n".join(sec_lns).upper(),
                        sec_dt,
                        m_code,
                        m_meta,
                        source_tag,
                    )
                )
            continue

        # 4. Check Rice Market Reports & Confirmed Exporter Deals ("KE VYAPAR HUYE" / "REPORT")
        is_vyapar = any(k in body_upper for k in ("VYAPAR HUA", "VYAPAR HUYE", "DEAL", "CONCLUDED"))
        is_report = "REPORT" in body_upper or "PRICE'S OF" in body_upper or is_vyapar
        if is_report:
            # Determine origin line / region
            origin = "Haryana / Delhi Line"
            if any(k in body_upper for k in ("UP LINE", "BAREILLY", "UTTAR", "ALIGARH", "SHAHJAHANPUR", "UP ORIGIN")):
                origin = "Western UP Line"
            elif "PUNJAB" in body_upper or "PATRAN" in body_upper or "AMRITSAR" in body_upper:
                origin = "Punjab Line"
            elif "RAJASTHAN" in body_upper or "BUNDI" in body_upper or "KOTA" in body_upper:
                origin = "Rajasthan Line"
            elif "MP LINE" in body_upper or "MADHYA" in body_upper or "SHEOPUR" in body_upper:
                origin = "MP Line"

            # Determine active buyers mentioned
            buyers_found = [b.title() for b in KNOWN_BUYERS if b in body_upper]
            buyer_str = ", ".join(buyers_found[:3]) if buyers_found else ("Exporter / Brand Party" if "EXPORTER" in body_upper else "Wholesale / Stockist")

            # Extract KETT whiteness if mentioned
            m_kett = re.search(r"KETT\s*(\d{2})", body_upper)
            kett = int(m_kett.group(1)) if m_kett else None

            # Extract tonnage if mentioned
            m_ton = re.search(r"(\d{2,4})\s*(?:TON|MT)\b", body_upper)
            tonnage = int(m_ton.group(1)) if m_ton else (50 if "2/GADHI" in body_upper or "2/TRUCK" in body_upper else None)

            # Sentiment from "#" commentary lines
            sent = 0.0
            if any(k in body_upper for k in ("STRONG DEMAND", "PLUS SIDE", "POSITIVE SIDE", "VERY STRONG", "GOOD DEMAND")):
                sent = 0.65
            elif any(k in body_upper for k in ("WEAK SIDE", "DOWN SIDE", "UNDER PRESSURE", "SLOW")):
                sent = -0.55

            for idx, ln in enumerate(lines):
                lu = ln.upper()
                for var in ("1718", "1121", "1509", "1401"):
                    if not re.search(r"\b" + var + r"\b", lu):
                        continue
                    if "PADDY" in lu:
                        continue
                    if "GOLDEN" in lu:
                        grade = "GOLDEN_SELLA"
                    elif "SELA" in lu or "SELLA" in lu:
                        grade = "SELLA"
                    elif "STEAM" in lu:
                        grade = "STEAM"
                    elif "RAW" in lu:
                        grade = "RAW"
                    else:
                        continue

                    cleaned_ln = re.sub(r"\(\s*20\d{2}\s*\)", " ", lu)
                    cleaned_ln = re.sub(r"\b(1718|1121|1509|1401|1847|1885|202\d|203\d)\b", " ", cleaned_ln)
                    prices = [int(p) for p in re.findall(r"\b([6-9]\d{3}|1[0-3]\d{3})\b", cleaned_ln)]
                    if not prices:
                        continue
                    p_min = float(min(prices))
                    p_max = float(max(prices))
                    if p_max - p_min > 800:
                        p_min = p_max
                    p_mid = round((p_min + p_max) / 2.0, 1)

                    dest = "Ex-Mill / Load"
                    if idx + 1 < len(lines) and "FOR " in lines[idx + 1].upper():
                        dest = lines[idx + 1].strip()
                    elif "FOR " in lu:
                        dest = ln[lu.find("FOR "):].strip()

                    rice_quotes.append({
                        "quote_date": iso_date,
                        "origin_region": origin,
                        "destination": dest[:60],
                        "variety": var,
                        "grade": grade,
                        "crop_age": "OLD" if "OLD" in lu else "NEW",
                        "min_price": p_min,
                        "max_price": p_max,
                        "mid_price": p_mid,
                        "kett_whiteness": kett,
                        "buyer_names": buyer_str,
                        "tonnage_mt": tonnage,
                        "is_confirmed_deal": 1 if is_vyapar else 0,
                        "sentiment_score": sent,
                        "source": source_tag,
                    })

    return {
        "paddy_quotes": paddy_quotes,
        "rice_quotes": rice_quotes,
        "market_events": market_events,
    }
