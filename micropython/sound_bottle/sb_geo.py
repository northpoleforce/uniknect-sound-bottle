# sb_geo.py - WGS-84/GCJ-02 纠偏、50m 围栏测距、雷达方位角投影与八方位罗盘

import math

_PI = 3.1415926535897932384626
_A = 6378245.0
_EE = 0.00669342162296594323

_DIRS_CN = ("正北", "东北", "正东", "东南", "正南", "西南", "正西", "西北")
_DIRS_EN = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


def _out_of_china(lat, lon):
    return not (72.004 <= lon <= 137.8347 and 0.8293 <= lat <= 55.8271)


def _transform_lat(x, y):
    ret = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * _PI) + 20.0 * math.sin(2.0 * x * _PI)) * 2.0 / 3.0
    ret += (20.0 * math.sin(y * _PI) + 40.0 * math.sin(y / 3.0 * _PI)) * 2.0 / 3.0
    ret += (160.0 * math.sin(y / 12.0 * _PI) + 320.0 * math.sin(y * _PI / 30.0)) * 2.0 / 3.0
    return ret


def _transform_lon(x, y):
    ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * _PI) + 20.0 * math.sin(2.0 * x * _PI)) * 2.0 / 3.0
    ret += (20.0 * math.sin(x * _PI) + 40.0 * math.sin(x / 3.0 * _PI)) * 2.0 / 3.0
    ret += (150.0 * math.sin(x / 12.0 * _PI) + 300.0 * math.sin(x / 30.0 * _PI)) * 2.0 / 3.0
    return ret


def wgs84_to_gcj02(lat, lon):
    lat = float(lat)
    lon = float(lon)
    if _out_of_china(lat, lon):
        return round(lat, 6), round(lon, 6)
    dlat = _transform_lat(lon - 105.0, lat - 35.0)
    dlon = _transform_lon(lon - 105.0, lat - 35.0)
    radlat = lat / 180.0 * _PI
    magic = math.sin(radlat)
    magic = 1.0 - _EE * magic * magic
    sqrtmagic = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((_A * (1.0 - _EE)) / (magic * sqrtmagic) * _PI)
    dlon = (dlon * 180.0) / (_A / sqrtmagic * math.cos(radlat) * _PI)
    return round(lat + dlat, 6), round(lon + dlon, 6)


def haversine_m(lat1, lon1, lat2, lon2):
    r = 6371000.0
    p1 = math.radians(float(lat1))
    p2 = math.radians(float(lat2))
    dp = math.radians(float(lat2) - float(lat1))
    dl = math.radians(float(lon2) - float(lon1))
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return round(2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a))), 1)


def compute_bearing_deg(lat1, lon1, lat2, lon2):
    p1 = math.radians(float(lat1))
    p2 = math.radians(float(lat2))
    dl = math.radians(float(lon2) - float(lon1))
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    brng = math.degrees(math.atan2(y, x))
    return round((brng + 360.0) % 360.0, 1)


def bearing_to_compass(deg):
    idx = int(((float(deg) + 22.5) % 360.0) // 45.0) & 7
    return _DIRS_CN[idx], _DIRS_EN[idx]


def project_to_radar(dist_m, bearing_deg, radar_range_m, radius_px):
    """将目标胶囊的极坐标 (距离, 方位角) 映射到雷达圆盘像素偏移 (dx, dy)，北向上(y轴负方向)。"""
    rng = max(10.0, float(radar_range_m))
    frac = min(1.0, max(0.0, float(dist_m) / rng))
    # 使用平方根压缩远距离，让 50m 内围栏区域在雷达屏上留有更清晰的空间分辨率
    r_scaled = math.sqrt(frac) * float(radius_px - 3)
    rad = math.radians(float(bearing_deg))
    dx = int(round(math.sin(rad) * r_scaled))
    dy = int(round(-math.cos(rad) * r_scaled))
    return dx, dy


def rank_capsules(my_lat, my_lon, capsules, fence_radius_m=50.0, radar_range_m=500.0):
    """计算全部附近胶囊的距离、方位角、是否在 50m 围栏内，并按距离由近及远排序。"""
    ranked = []
    if my_lat is None or my_lon is None or not capsules:
        return ranked
    fence_r = float(fence_radius_m)
    radar_r = float(radar_range_m)
    for cap in capsules:
        clat = cap.get("lat")
        clon = cap.get("lon")
        if clat is None or clon is None:
            continue
        dist = haversine_m(my_lat, my_lon, clat, clon)
        if dist > radar_r * 1.5 and dist > 2000.0:
            continue
        brng = compute_bearing_deg(my_lat, my_lon, clat, clon)
        dir_cn, dir_en = bearing_to_compass(brng)
        item = dict(cap)
        item["dist_m"] = dist
        item["bearing_deg"] = brng
        item["dir_cn"] = dir_cn
        item["dir_en"] = dir_en
        item["in_fence"] = dist <= fence_r
        ranked.append(item)
    ranked.sort(key=lambda x: x["dist_m"])
    return ranked


def parse_gnss_datetime(date_str, utc_time_str):
    try:
        ds = str(date_str).strip()
        ts = str(utc_time_str).strip().split(".")[0]
        if len(ds) != 6 or len(ts) < 6:
            return None
        day = int(ds[0:2])
        month = int(ds[2:4])
        year = 2000 + int(ds[4:6])
        hh = int(ts[0:2])
        mm = int(ts[2:4])
        ss = int(ts[4:6])
        if 2024 <= year <= 2099 and 1 <= month <= 12 and 1 <= day <= 31:
            return (year, month, day, hh, mm, ss)
    except Exception:
        pass
    return None


def rsrp_to_csq(rsrp):
    if rsrp is None:
        return None
    try:
        csq = int(round((float(rsrp) + 113.0) / 2.0))
        return max(0, min(31, csq))
    except Exception:
        return None


def sinr_raw_to_db(raw):
    try:
        v = float(raw)
        if v > 30.0:
            return round(v / 2.0 - 23.5, 1)
        return round(v, 1)
    except Exception:
        return None


def build_amap_url(lat, lon, label="SoundBottle"):
    if lat is None or lon is None:
        return ""
    glat, glon = wgs84_to_gcj02(lat, lon)
    return "https://uri.amap.com/marker?position=%.6f,%.6f&name=%s" % (glon, glat, label)
