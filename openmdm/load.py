"""Load a daily meter file. Loading the same content again does nothing."""
import hashlib
from datetime import date
from pathlib import Path

from .db import exclusive

PARSE = """
CREATE TEMPORARY TABLE parsed AS
WITH splitByChar(',', line) AS p, toUInt16OrZero(p[5]) AS mins, arraySlice(p, 9) AS v
SELECT line, p[2] AS meter_id, p[3] AS channel, mins,
       toDecimal64OrNull(p[7], 3) AS start_reg, toDecimal64OrNull(p[8], 3) AS end_reg,
       arrayMap(x -> toDecimal64OrNull(x, 3), v) AS vals,
       multiIf(mc.interval_min = 0, 'unknown_channel',
               mins != mc.interval_min OR p[4] != mc.unit, 'unit_or_interval_mismatch',
               length(v) != intDiv(1440, mc.interval_min), 'wrong_interval_count',
               p[6] != {start:String}, 'wrong_start_time',
               start_reg IS NULL OR end_reg IS NULL, 'bad_register',
               arrayExists((x, d) -> x != '' AND d IS NULL, v, vals), 'bad_value', '') AS problem
FROM lines LEFT JOIN (SELECT * FROM meter_channel FINAL) AS mc
  ON mc.meter_id = splitByChar(',', line)[2] AND mc.channel = splitByChar(',', line)[3]
WHERE startsWith(line, 'D,')
"""


def load_file(pg, ch, path):
    data = Path(path).read_bytes()
    lines = data.rstrip(b"\n").split(b"\n")
    header, trailer = lines[0].decode().split(","), lines[-1].decode().split(",")
    if header[:2] != ["H", "1"] or len(header) != 3:
        raise ValueError(f"{path}: not a version 1 meter file")
    read_date = date.fromisoformat(header[2])
    records = sum(l.startswith(b"D,") for l in lines)
    if trailer != ["T", str(records)] or records != len(lines) - 2:
        raise ValueError(f"{path}: truncated or damaged, record count does not match the trailer")

    digest = hashlib.sha256(data).hexdigest()
    with exclusive(pg):
        if pg.execute("SELECT 1 FROM file_load WHERE sha256 = %s AND status = 'loaded'", (digest,)).fetchone():
            return {"file": str(path), "skipped": "already loaded"}
        load_id = pg.execute(
            "INSERT INTO file_load (file_name, sha256, read_date, records) VALUES (%s, %s, %s, %s) "
            "RETURNING load_id", (Path(path).name, digest, read_date, records)).fetchone()[0]

        ch.command("DROP TEMPORARY TABLE IF EXISTS lines")
        ch.command("DROP TEMPORARY TABLE IF EXISTS parsed")
        ch.command("CREATE TEMPORARY TABLE lines (line String)")
        ch.raw_insert("lines", insert_block=data, fmt="LineAsString")
        ch.command(PARSE, parameters={"start": f"{read_date}T00:00:00-05:00"})
        args = {"load": load_id, "d": read_date}
        ch.command("""
            INSERT INTO load_issue
            SELECT {load:UInt64}, problem, meter_id, channel, substring(line, 1, 200) FROM parsed WHERE problem != ''
            UNION ALL
            SELECT {load:UInt64}, if(uniqExact(line) = 1, 'duplicate_record', 'conflicting_records'),
                   meter_id, channel, toString(count()) FROM parsed WHERE problem = ''
            GROUP BY meter_id, channel HAVING count() > 1""", parameters=args)
        # Identical copies collapse to one. Conflicting copies are left out, so VEE sees a missing day.
        ch.command("""
            INSERT INTO raw_block
            SELECT {d:Date}, meter_id, channel, {load:UInt64}, any(mins), assumeNotNull(any(start_reg)),
                   assumeNotNull(any(end_reg)), any(vals)
            FROM parsed WHERE problem = '' GROUP BY meter_id, channel HAVING uniqExact(line) = 1""", parameters=args)
        # Until this commit, everything written above is invisible to VEE.
        pg.execute("UPDATE file_load SET status = 'loaded', loaded_at = now() WHERE load_id = %s", (load_id,))
        issues = dict(ch.query("SELECT kind, count() FROM load_issue WHERE load_id = {load:UInt64} GROUP BY kind",
                               parameters=args).result_rows)
    return {"file": str(path), "load_id": load_id, "records": records, "issues": issues}
