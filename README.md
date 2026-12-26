# Printify (Flask + Supabase PostgreSQL)

Structured like Rescue Lane: `main.py` (config, models, startup schema check, services, routes),
`forms.py` (Flask-WTF forms), `templates/` (admin pages in `templates/admin/`, sidebar layout `_shell.html`), `static/`.

## Run
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env   # then fill SECRET_KEY, SUPABASE and the mail settings
python seed.py           # once: loads categories, prices, products and coupons
python main.py
```
Production: `gunicorn main:app` with `FLASK_ENV=production`.

## Notes
- Use a new Supabase project. Rescue Lane also has a `users` table with different columns.
- Tables are created on startup with row level security enabled, which blocks Supabase's public API.
- Data already in MySQL is not copied over.
- Uploaded files are saved on local disk in `uploads/`, not in Supabase.
