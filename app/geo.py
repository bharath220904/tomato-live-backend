import math

def distance_km(lat1, lng1, lat2, lng2):
    a, b = math.radians(lat1), math.radians(lat2)
    dlat, dlng = b-a, math.radians(lng2-lng1)
    h = math.sin(dlat/2)**2 + math.cos(a)*math.cos(b)*math.sin(dlng/2)**2
    return 6371.0088 * 2 * math.asin(min(1, math.sqrt(h)))

def put_location(c, rider_id, lat, lng, now):
    row = c.execute("SELECT rowid FROM actors WHERE id=? AND role='rider'", (rider_id,)).fetchone()
    if row is None:
        return False
    c.execute("UPDATE actors SET lat=?,lng=?,last_ping=? WHERE id=?", (lat,lng,now,rider_id))
    c.execute("INSERT OR REPLACE INTO rider_geo VALUES(?,?,?,?,?)", (row[0],lat,lat,lng,lng))
    return True

def nearby(c, lat, lng, radius, now, offline, available_only=False):
    dlat = radius / 110.5
    # Conservative bounding box, followed by exact Haversine filtering.
    extreme = min(89.99, abs(lat) + dlat)
    dlng = radius / (110.5 * max(0.0001, math.cos(math.radians(extreme))))
    params = [lat-dlat, lat+dlat]
    predicate = "g.max_lat>=? AND g.min_lat<=?"
    if lng-dlng >= -180 and lng+dlng <= 180:
        predicate += " AND g.max_lng>=? AND g.min_lng<=?"
        params += [lng-dlng,lng+dlng]
    params += [now-offline]
    capacity = ""
    if available_only:
        # Indexed, correlated counts avoid two Python/SQLite calls for every
        # candidate, and exclude full riders before computing distances.
        capacity = """ AND a.capacity > (
            (SELECT COUNT(*) FROM orders o WHERE o.rider_id=a.id AND o.status IN ('READY','PICKED_UP')) +
            (SELECT COUNT(*) FROM offers f WHERE f.rider_id=a.id AND f.state='PENDING' AND f.expires_at>?)
        )"""
        params.append(now)
    rows = c.execute(f"""SELECT a.* FROM rider_geo g JOIN actors a ON a.rowid=g.actor_rowid
        WHERE {predicate} AND a.role='rider' AND a.last_ping>?{capacity}""", params).fetchall()
    result = []
    for r in rows:
        dist = distance_km(lat,lng,r["lat"],r["lng"])
        if dist <= radius:
            result.append((dist,r))
    return sorted(result, key=lambda x:(x[0],x[1]["id"]))
