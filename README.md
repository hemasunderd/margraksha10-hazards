# MargRaksha10 shared hazards

Bad roads reported by drivers. The MargRaksha10 app reads `Bad_Roads_Log.csv`
when it opens and when a drive starts, and warns drivers near each active row.

Everything here is public, including the exact place and time of each report.

## Approving a report

1. Open the report under **Issues** and check it.
2. Copy the row or rows under "To merge into Bad_Roads_Log.csv".
3. Open `Bad_Roads_Log.csv`, choose **Edit**, and paste them below the last row.
4. Commit to `main`, then close the issue.

Phones pick it up the next time the app opens or a drive starts with internet,
usually within about five minutes of the commit.

## Reports without an account

Drivers can also send hazards from the app without an account. Phones read these
from public relays by themselves. The workflow
**Reports** collects them when GitHub starts it, which can take hours (to start it
at once: **Actions**, **Reports**, **Run workflow**), and lists them in
`Reported_Hazards.csv` on the branch `reports`, which the app reads too, and
where wrong ones can be taken out. They
need no approval, so only the kind of hazard, its place and the day are taken,
never free text, and each runs out by itself: accidents after a day, potholes
after 90 days. To take a wrong one out, delete its row on that branch; it does
not come back.

## Live trips

The branch `gh-pages` holds the page where family follows a drive that was
shared live from the app. It keeps nothing.

## When a road is repaired

Change `Active` to `Resolved` in its row. Do not empty the list: phones keep
the last rows they had when the file has none.

## Rows

- Keep the first line of the file as it is. The app ignores the file without it.
- `Road_Area` must hold the position in quotes, such as `"17.40000, 78.50000"`.
- `Vehicle_Affected` is `Both`, `Car` or `Two-Wheeler`.

## Places in India

The branch `places` holds lists of places in all of India, from
[Overture Maps](https://overturemaps.org) (CDLA-Permissive-2.0, see
`LICENSE-places.txt`). The app downloads them. The workflow **Places** makes
them anew on the 26th of each month with `build_places.py`; nothing has to be
done by hand. To start it earlier: **Actions**, **Places**, **Run workflow**.

## Traffic

The branch `traffic` holds how fast the buses of some cities went lately:
"[Live bus data](https://reclaim.city), via reclaim.city", under CC BY 4.0. The
workflow **Traffic** asks for them twice an hour with `collect_traffic.py`, and
the app reads them here, so that no phone has to tell where it is.

## Roads in India

The branch `roads` holds the roads of all India, for finding the way and
drawing the map without internet. © OpenStreetMap contributors, by way of
Overture Maps (ODbL 1.0, see `LICENSE-roads.txt`). The workflow **Roads** makes
them anew each month with `build_roads.py`, in the same way.

## Detailed map of India

The releases named `map-…` hold the detailed map of all India, for the app to
save on the phone when the driver asks for it. © OpenMapTiles © OpenStreetMap
contributors (see `LICENSE-map.txt`). The branch `map` lists the latest files.
The workflow **Map** makes them anew each month with `build_map.py`.
