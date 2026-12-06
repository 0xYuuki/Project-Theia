import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


CITY_TIMEZONES = {
    "utc": ("UTC", "UTC"),
    "gmt": ("GMT", "UTC"),
    "manila": ("Manila", "Asia/Manila"),
    "tokyo": ("Tokyo", "Asia/Tokyo"),
    "seoul": ("Seoul", "Asia/Seoul"),
    "singapore": ("Singapore", "Asia/Singapore"),
    "hong kong": ("Hong Kong", "Asia/Hong_Kong"),
    "beijing": ("Beijing", "Asia/Shanghai"),
    "shanghai": ("Shanghai", "Asia/Shanghai"),
    "taipei": ("Taipei", "Asia/Taipei"),
    "bangkok": ("Bangkok", "Asia/Bangkok"),
    "jakarta": ("Jakarta", "Asia/Jakarta"),
    "sydney": ("Sydney", "Australia/Sydney"),
    "melbourne": ("Melbourne", "Australia/Melbourne"),
    "auckland": ("Auckland", "Pacific/Auckland"),
    "dubai": ("Dubai", "Asia/Dubai"),
    "delhi": ("Delhi", "Asia/Kolkata"),
    "mumbai": ("Mumbai", "Asia/Kolkata"),
    "india": ("India", "Asia/Kolkata"),
    "london": ("London", "Europe/London"),
    "uk": ("London", "Europe/London"),
    "paris": ("Paris", "Europe/Paris"),
    "berlin": ("Berlin", "Europe/Berlin"),
    "amsterdam": ("Amsterdam", "Europe/Amsterdam"),
    "zurich": ("Zurich", "Europe/Zurich"),
    "rome": ("Rome", "Europe/Rome"),
    "madrid": ("Madrid", "Europe/Madrid"),
    "new york": ("New York", "America/New_York"),
    "nyc": ("New York", "America/New_York"),
    "est": ("US Eastern", "America/New_York"),
    "edt": ("US Eastern", "America/New_York"),
    "boston": ("Boston", "America/New_York"),
    "chicago": ("Chicago", "America/Chicago"),
    "cst": ("US Central", "America/Chicago"),
    "denver": ("Denver", "America/Denver"),
    "los angeles": ("Los Angeles", "America/Los_Angeles"),
    "la": ("Los Angeles", "America/Los_Angeles"),
    "san francisco": ("San Francisco", "America/Los_Angeles"),
    "pst": ("US Pacific", "America/Los_Angeles"),
    "pdt": ("US Pacific", "America/Los_Angeles"),
    "seattle": ("Seattle", "America/Los_Angeles"),
    "toronto": ("Toronto", "America/Toronto"),
    "vancouver": ("Vancouver", "America/Vancouver"),
    "sao paulo": ("Sao Paulo", "America/Sao_Paulo"),
}

UNIT_ALIASES = {
    # Length (base: meter)
    "mm": ("length", 0.001, "mm"),
    "millimeter": ("length", 0.001, "mm"),
    "millimeters": ("length", 0.001, "mm"),
    "cm": ("length", 0.01, "cm"),
    "centimeter": ("length", 0.01, "cm"),
    "centimeters": ("length", 0.01, "cm"),
    "m": ("length", 1.0, "m"),
    "meter": ("length", 1.0, "m"),
    "meters": ("length", 1.0, "m"),
    "km": ("length", 1000.0, "km"),
    "kilometer": ("length", 1000.0, "km"),
    "kilometers": ("length", 1000.0, "km"),
    "in": ("length", 0.0254, "in"),
    "inch": ("length", 0.0254, "in"),
    "inches": ("length", 0.0254, "in"),
    "ft": ("length", 0.3048, "ft"),
    "foot": ("length", 0.3048, "ft"),
    "feet": ("length", 0.3048, "ft"),
    "yd": ("length", 0.9144, "yd"),
    "yard": ("length", 0.9144, "yd"),
    "yards": ("length", 0.9144, "yd"),
    "mi": ("length", 1609.344, "mi"),
    "mile": ("length", 1609.344, "mi"),
    "miles": ("length", 1609.344, "mi"),
    # Mass (base: gram)
    "mg": ("mass", 0.001, "mg"),
    "g": ("mass", 1.0, "g"),
    "gram": ("mass", 1.0, "g"),
    "grams": ("mass", 1.0, "g"),
    "kg": ("mass", 1000.0, "kg"),
    "kilogram": ("mass", 1000.0, "kg"),
    "kilograms": ("mass", 1000.0, "kg"),
    "oz": ("mass", 28.349523125, "oz"),
    "ounce": ("mass", 28.349523125, "oz"),
    "ounces": ("mass", 28.349523125, "oz"),
    "lb": ("mass", 453.59237, "lb"),
    "lbs": ("mass", 453.59237, "lb"),
    "pound": ("mass", 453.59237, "lb"),
    "pounds": ("mass", 453.59237, "lb"),
    # Data (base: byte, decimal SI / binary common)
    "b": ("data", 1.0, "B"),
    "byte": ("data", 1.0, "B"),
    "bytes": ("data", 1.0, "B"),
    "kb": ("data", 1024.0, "KB"),
    "mb": ("data", 1024.0 ** 2, "MB"),
    "gb": ("data", 1024.0 ** 3, "GB"),
    "tb": ("data", 1024.0 ** 4, "TB"),
    # Volume (base: liter)
    "ml": ("volume", 0.001, "mL"),
    "l": ("volume", 1.0, "L"),
    "liter": ("volume", 1.0, "L"),
    "liters": ("volume", 1.0, "L"),
    "gal": ("volume", 3.785411784, "gal"),
    "gallon": ("volume", 3.785411784, "gal"),
    "gallons": ("volume", 3.785411784, "gal"),
    "cup": ("volume", 0.2365882365, "cups"),
    "cups": ("volume", 0.2365882365, "cups"),
    # Speed (base: m/s)
    "m/s": ("speed", 1.0, "m/s"),
    "km/h": ("speed", 1 / 3.6, "km/h"),
    "kph": ("speed", 1 / 3.6, "km/h"),
    "mph": ("speed", 0.44704, "mph"),
    # Temperature
    "c": ("temp", 1.0, "°C"),
    "celsius": ("temp", 1.0, "°C"),
    "f": ("temp", 1.0, "°F"),
    "fahrenheit": ("temp", 1.0, "°F"),
    "k": ("temp", 1.0, "K"),
    "kelvin": ("temp", 1.0, "K"),
}


def timezone_reply(command, time_format=24):
    match = re.fullmatch(
        r"(?:what(?:'s|’s| is) the time|what time is it|check time|time)\s+in\s+(.+)",
        command,
        re.IGNORECASE,
    )
    if match is None:
        return None
    raw_place = " ".join(match[1].split()).strip(" .?!")
    key = raw_place.casefold()
    if key in CITY_TIMEZONES:
        label, tz_name = CITY_TIMEZONES[key]
    else:
        label = raw_place
        tz_name = raw_place.replace(" ", "_")
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        return None
    now = datetime.now(tz)
    if time_format == 12:
        period = "AM" if now.hour < 12 else "PM"
        clock = f"{now.hour % 12 or 12}:{now.minute:02d} {period}"
    else:
        clock = now.strftime("%H:%M")
    return f"It's {clock} in {label} ({now:%a, %b %d})."


def convert_reply(command):
    clean = " ".join(command.split()).rstrip(" .?!")
    match = re.fullmatch(
        r"(?:convert\s+|what(?:'s|’s| is)\s+|how many\s+)?(-?\d+(?:\.\d+)?)\s*°?\s*([a-z/]+)\s+(?:to|in|into)\s+°?\s*([a-z/]+)",
        clean,
        re.IGNORECASE,
    )
    if match is None:
        return None
    val = float(match[1])
    src_info = UNIT_ALIASES.get(match[2].casefold())
    dst_info = UNIT_ALIASES.get(match[3].casefold())
    if src_info is None or dst_info is None or src_info[0] != dst_info[0]:
        return None
    kind, src_scale, src_label = src_info
    _, dst_scale, dst_label = dst_info
    if kind == "temp":
        if src_label == "°C":
            c = val
        elif src_label == "°F":
            c = (val - 32.0) * 5.0 / 9.0
        else:
            c = val - 273.15
        if dst_label == "°C":
            out = c
        elif dst_label == "°F":
            out = c * 9.0 / 5.0 + 32.0
        else:
            out = c + 273.15
    else:
        out = (val * src_scale) / dst_scale
    rounded = round(out, 4)
    if rounded == int(rounded):
        formatted = f"{int(rounded)}"
    else:
        formatted = f"{rounded:g}"
    src_disp = f"{int(val)}" if val == int(val) else f"{val:g}"
    return f"{src_disp} {src_label} is {formatted} {dst_label}."


_WEEKDAYS = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
}

_HOLIDAYS = {
    "christmas": (12, 25),
    "christmas day": (12, 25),
    "xmas": (12, 25),
    "new year": (1, 1),
    "new years": (1, 1),
    "new year's": (1, 1),
    "new year's day": (1, 1),
    "new years day": (1, 1),
    "halloween": (10, 31),
    "valentine's day": (2, 14),
    "valentines day": (2, 14),
    "valentines": (2, 14),
}


def _parse_target_date(raw, today):
    key = " ".join(raw.split()).strip(" .?!").casefold()
    if key in _HOLIDAYS:
        month, day = _HOLIDAYS[key]
        candidate = date(today.year, month, day)
        return candidate if candidate >= today else date(today.year + 1, month, day)
    if key in _WEEKDAYS:
        target_wd = _WEEKDAYS[key]
        delta = (target_wd - today.weekday()) % 7
        return today + timedelta(days=delta or 7)
    try:
        return date.fromisoformat(key)
    except ValueError:
        pass
    cleaned_raw = raw.strip(" .?!")
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%B %d %Y", "%b %d %Y"):
        try:
            return datetime.strptime(cleaned_raw, fmt).date()
        except ValueError:
            continue
    for fmt in ("%B %d %Y", "%b %d %Y"):
        for year in (today.year, today.year + 1):
            try:
                candidate = datetime.strptime(f"{cleaned_raw} {year}", fmt).date()
            except ValueError:
                continue
            if candidate >= today:
                return candidate
    return None


def date_math_reply(command, *, today=None):
    """Answer offline relative date arithmetic and countdowns."""
    clean = " ".join(command.split()).rstrip(" .?!")
    base = datetime.now().date() if today is None else today

    offset_match = re.fullmatch(
        r"what (?:date|day)(?: is it| is| will it be)? (?:in )?(\d+)\s+(day|days|week|weeks)\s+(from now|from today|ahead|ago|back)",
        clean,
        re.IGNORECASE,
    ) or re.fullmatch(
        r"what (?:date|day) (?:is it|is|will it be) in (\d+)\s+(day|days|week|weeks)",
        clean,
        re.IGNORECASE,
    )
    if offset_match:
        count = int(offset_match[1])
        if count > 36500:
            return "Use a smaller number of days or weeks."
        days = count * 7 if offset_match[2].casefold().startswith("week") else count
        direction = (offset_match[3].casefold() if len(offset_match.groups()) >= 3 else "")
        if direction in {"ago", "back"}:
            target = base - timedelta(days=days)
            return f"{count} {offset_match[2].casefold()} ago was {target:%A, %B %d, %Y}."
        target = base + timedelta(days=days)
        return f"In {count} {offset_match[2].casefold()}, it will be {target:%A, %B %d, %Y}."

    until_match = re.fullmatch(
        r"(?:how many days(?: are there)?|days|countdown)(?: until| till| to)\s+(.+)",
        clean,
        re.IGNORECASE,
    )
    if until_match:
        target = _parse_target_date(until_match[1], base)
        if target is None:
            return None
        diff = (target - base).days
        formatted = f"{target:%B %d, %Y}"
        if diff == 0:
            return f"{formatted} is today."
        if diff == 1:
            return f"There is 1 day until {formatted}."
        if diff > 1:
            return f"There are {diff} days until {formatted}."
        past = abs(diff)
        noun = "day" if past == 1 else "days"
        return f"{formatted} was {past} {noun} ago."
    return None
