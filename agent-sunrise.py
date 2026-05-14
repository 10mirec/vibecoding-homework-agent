import os
import json
import requests
from datetime import date, timedelta
from openai import OpenAI
from dotenv import load_dotenv

load_dotenv()

client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))

# --- Pomocná funkcia: geocoding ---

def geocode(city: str, country: str = None):
    """Preloží názov mesta na GPS súradnice."""
    resp = requests.get(
        "https://geocoding-api.open-meteo.com/v1/search",
        params={"name": city, "count": 10, "language": "sk"},
    )
    data = resp.json()
    if not data.get("results"):
        return None

    results = data["results"]
    if country:
        filtered = [r for r in results if r.get("country_code", "").lower() == country.lower()
                     or country.lower() in r.get("country", "").lower()]
        if filtered:
            results = filtered

    r = results[0]
    return {
        "name": r["name"],
        "country": r.get("country", ""),
        "lat": r["latitude"],
        "lon": r["longitude"],
        "timezone": r.get("timezone", "UTC"),
    }


# --- Tool implementácie ---

def get_sunrise_sunset_week(city: str, start_date: str, end_date: str, country: str = None):
    """Vráti časy východu a západu slnka pre dané mesto na každý deň v rozsahu dátumov."""
    loc = geocode(city, country)
    if not loc:
        return {"error": f"Mesto '{city}' sa nepodarilo nájsť"}

    days = []
    current = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)

    while current <= end:
        resp = requests.get(
            "https://api.sunrise-sunset.org/json",
            params={"lat": loc["lat"], "lng": loc["lon"], "date": current.isoformat(), "formatted": 0},
        )
        data = resp.json()
        if data["status"] == "OK":
            r = data["results"]
            days.append({
                "date": current.isoformat(),
                "day_of_week": current.strftime("%A"),
                "sunrise": r["sunrise"],
                "sunset": r["sunset"],
                "blue_hour_morning_start": r["civil_twilight_begin"],
                "golden_hour_evening_end": r["civil_twilight_end"],
                "day_length_hours": round(r["day_length"] / 3600, 2),
            })
        current += timedelta(days=1)

    return {"city": loc["name"], "country": loc["country"], "lat": loc["lat"], "lon": loc["lon"], "days": days}


def get_weather_forecast(city: str, start_date: str, end_date: str, country: str = None):
    """Vráti predpoveď počasia s hodinovými dátami okolo východu a západu slnka."""
    loc = geocode(city, country)
    if not loc:
        return {"error": f"Mesto '{city}' sa nepodarilo nájsť"}

    # ECMWF model - najspoľahlivejší pre Európu
    # Najprv hodinové dáta z ECMWF (nemá precipitation_probability)
    resp_ecmwf = requests.get(
        "https://api.open-meteo.com/v1/forecast",
        params={
            "latitude": loc["lat"],
            "longitude": loc["lon"],
            "hourly": "cloud_cover,precipitation,temperature_2m,weather_code,wind_speed_10m",
            "daily": "sunrise,sunset",
            "timezone": loc["timezone"],
            "start_date": start_date,
            "end_date": end_date,
            "models": "ecmwf_ifs025",
        },
    )
    resp = resp_ecmwf
    data = resp.json()
    hourly = data["hourly"]
    daily = data["daily"]

    weather_codes = {
        0: "jasno", 1: "prevažne jasno", 2: "polojasno", 3: "zamračené",
        45: "hmla", 48: "námraza", 51: "mrholenie", 53: "mrholenie",
        55: "husté mrholenie", 61: "slabý dážď", 63: "dážď", 65: "silný dážď",
        71: "slabé sneženie", 73: "sneženie", 75: "husté sneženie",
        80: "prehánky", 81: "prehánky", 82: "silné prehánky",
        95: "búrka", 96: "búrka s krupobitím", 99: "silná búrka s krupobitím",
    }

    # Vytvor index hodinových dát podľa času
    hourly_by_time = {}
    for i, t in enumerate(hourly["time"]):
        hourly_by_time[t] = {
            "cloud_cover": hourly["cloud_cover"][i],
            "precipitation_mm": hourly["precipitation"][i],
            "temperature": hourly["temperature_2m"][i],
            "weather_code": hourly["weather_code"][i],
            "wind_speed": hourly["wind_speed_10m"][i],
        }

    days = []
    for i in range(len(daily["sunrise"])):
        sunrise_time = daily["sunrise"][i]  # napr. "2026-04-13T06:11"
        sunset_time = daily["sunset"][i]
        day_date = sunrise_time[:10]

        # Hodinové dáta okolo východu slnka (hodina pred a hodina po)
        sunrise_hour = int(sunrise_time[11:13])
        sunrise_hours = [f"{day_date}T{h:02d}:00" for h in range(max(0, sunrise_hour - 1), min(24, sunrise_hour + 2))]

        # Hodinové dáta okolo západu slnka (hodina pred a hodina po)
        sunset_hour = int(sunset_time[11:13])
        sunset_hours = [f"{day_date}T{h:02d}:00" for h in range(max(0, sunset_hour - 1), min(24, sunset_hour + 2))]

        def avg_data(hours):
            vals = [hourly_by_time[h] for h in hours if h in hourly_by_time]
            if not vals:
                return None
            return {
                "cloud_cover_percent": round(sum(v["cloud_cover"] for v in vals) / len(vals)),
                "precipitation_mm": round(sum(v["precipitation_mm"] for v in vals), 1),
                "temperature_c": round(sum(v["temperature"] for v in vals) / len(vals), 1),
                "conditions": weather_codes.get(vals[len(vals)//2]["weather_code"], "neznáme"),
                "wind_speed_kmh": round(max(v["wind_speed"] for v in vals), 1),
            }

        days.append({
            "date": day_date,
            "sunrise_time": sunrise_time,
            "sunset_time": sunset_time,
            "weather_at_sunrise": avg_data(sunrise_hours),
            "weather_at_sunset": avg_data(sunset_hours),
        })

    return {"city": loc["name"], "country": loc["country"], "days": days}


# --- Definícia tools pre OpenAI ---

tools = [
    {
        "type": "function",
        "function": {
            "name": "get_sunrise_sunset_week",
            "description": "Vráti časy východu slnka, západu slnka, blue hour (ráno) a golden hour (večer) pre dané mesto na každý deň v zadanom rozsahu dátumov.",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "Názov mesta, napr. 'Praha', 'Berlin'"},
                    "country": {"type": "string", "description": "Krajina pre upresnenie, napr. 'Czechia', 'CZ'. Použi ak môže byť viac miest s rovnakým názvom."},
                    "start_date": {"type": "string", "description": "Začiatočný dátum vo formáte YYYY-MM-DD"},
                    "end_date": {"type": "string", "description": "Koncový dátum vo formáte YYYY-MM-DD"},
                },
                "required": ["city", "start_date", "end_date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_weather_forecast",
            "description": "Vráti predpoveď počasia z modelu ECMWF (najspoľahlivejší pre Európu) s presnou oblačnosťou OKOLO VÝCHODU a OKOLO ZÁPADU slnka. Údaje sú z hodinových dát +-1h od východu/západu. precipitation_mm je množstvo zrážok v mm (0 = bez dažďa).",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "Názov mesta, napr. 'Praha', 'Berlin'"},
                    "country": {"type": "string", "description": "Krajina pre upresnenie, napr. 'Czechia', 'CZ'. Použi ak môže byť viac miest s rovnakým názvom."},
                    "start_date": {"type": "string", "description": "Začiatočný dátum vo formáte YYYY-MM-DD"},
                    "end_date": {"type": "string", "description": "Koncový dátum vo formáte YYYY-MM-DD"},
                },
                "required": ["city", "start_date", "end_date"],
            },
        },
    },
]

available_functions = {
    "get_sunrise_sunset_week": get_sunrise_sunset_week,
    "get_weather_forecast": get_weather_forecast,
}

# --- Agent loop ---

def run_agent(user_message: str, model="gpt-5.4"):
    messages = [
        {"role": "system", "content": (
            "Si expertný asistent pre fotografov. Máš nástroje na zistenie časov východu/západu slnka a predpovede počasia. "
            "Keď odporúčaš najlepší čas na fotenie východu alebo západu slnka, zohľadni: "
            "1) Oblačnosť - ideálne 20-60% oblačnosť vytvára dramatické farby, jasno býva nudné, zamračené (nad 80%) zase bez farieb. "
            "2) Zrážky - dážď je nevhodný, čím nižšia pravdepodobnosť tým lepšie. "
            "3) Blue hour (ráno) - obdobie pred východom slnka s krásnym modrým svetlom. Začni fotiť na začiatku blue hour. "
            "4) Golden hour (ráno) - obdobie hneď po východe slnka so zlatým svetlom. "
            "5) Golden hour (večer) - obdobie pred západom slnka so zlatým svetlom. "
            "6) Blue hour (večer) - obdobie po západe slnka s modrým svetlom, končí na konci civil twilight. "
            "DÔLEŽITÉ: Odporuč TOP 3 najlepšie dni pre VÝCHOD slnka a TOP 3 najlepšie dni pre ZÁPAD slnka, zoradené od najlepšieho. "
            "Pre každý deň uveď hodnotenie podmienok (výborné/dobré/priemerné), čas príchodu, a dôvod hodnotenia. "
            "Použi údaje o oblačnosti PRESNE okolo východu/západu slnka (weather_at_sunrise / weather_at_sunset), nie denný priemer. "
            "DÔLEŽITÉ: Pri meste Praha vždy použi country='Czechia' aby si sa uistil že ide o Prahu v Česku. "
            f"Dnešný dátum je {date.today().isoformat()}. "
            "Odpovedaj po slovensky."
        )},
        {"role": "user", "content": user_message},
    ]

    print(f"\n{'='*60}")
    print(f"Používateľ: {user_message}")
    print(f"{'='*60}")

    while True:
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            tools=tools,
            tool_choice="auto",
        )

        msg = response.choices[0].message

        if not msg.tool_calls:
            print(f"\nAgent: {msg.content}")
            return msg.content

        messages.append(msg)

        for tool_call in msg.tool_calls:
            fn_name = tool_call.function.name
            fn_args = json.loads(tool_call.function.arguments)

            print(f"\n🔧 Volám tool: {fn_name}({json.dumps(fn_args, ensure_ascii=False)})")

            fn = available_functions[fn_name]
            result = fn(**fn_args)

            print(f"   Výsledok: {json.dumps(result, ensure_ascii=False, indent=2)}")

            messages.append({
                "role": "tool",
                "tool_call_id": tool_call.id,
                "content": json.dumps(result),
            })


# --- Spustenie ---

if __name__ == "__main__":
    tomorrow = date.today() + timedelta(days=1)
    end = tomorrow + timedelta(days=6)

    run_agent(
        f"Kedy je najvhodnejší čas ísť fotiť východ a západ slnka v Prahe (Česko) v najbližších 7 dňoch "
        f"({tomorrow.isoformat()} až {end.isoformat()})? "
        f"Odporuč top 3 dni pre východ a top 3 dni pre západ slnka + daj pravdepodobnosť na každý deň"
    )
