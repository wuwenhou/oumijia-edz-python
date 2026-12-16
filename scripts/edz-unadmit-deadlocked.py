"""Un-admit volume groups whose members are held (reversible deadlock relief).

A held member reserves disk that it can never use, which blocks all downloads.
Un-admitting is safe: the download manager re-admits a group when space allows,
and no data is deleted.
"""
import sqlite3

db = sqlite3.connect("/data/state-v2.sqlite3", timeout=30)
db.execute("PRAGMA busy_timeout=30000")
rows = db.execute(
    "SELECT v.chat_id, v.group_name, SUM(CASE WHEN j.state='held' THEN 1 ELSE 0 END) AS held "
    "FROM volume_plan v JOIN volume_plan_members m USING(chat_id,group_name) JOIN jobs j ON j.id=m.job_id "
    "WHERE v.admitted=1 GROUP BY v.chat_id, v.group_name").fetchall()
changed = 0
with db:
    for chat_id, group_name, held in rows:
        if held:
            db.execute("UPDATE volume_plan SET admitted=0 WHERE chat_id=? AND group_name=?", (chat_id, group_name))
            changed += 1
print("unadmitted_deadlocked_groups", changed)
db.close()
