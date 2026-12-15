# Postdoc & Lecturer Finder

A phone-friendly job page for Dr. Amr Ismaiel: Postdoc and lecturer / instructor positions in wind energy, aeroelasticity and mechanical engineering, in Europe, Japan, Taiwan, the USA and the Gulf.
The jobs come from LinkedIn's public job listings. The page is rebuilt automatically every morning by GitHub Actions
and published with GitHub Pages.

- `site.json`: everything about the person: countries, searches, role types, skills and scoring.
- `update_jobs.py`: fetches the jobs and builds the page (no need to edit it).
- `index.html`: the page template. `job_finder.py`: reads LinkedIn's public job listings.
- `.github/workflows/update.yml`: runs the update every morning (04:00 UTC) and publishes the page.

To update right away: **Actions** tab → **Update jobs** → **Run workflow**.
