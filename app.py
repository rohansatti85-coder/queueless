"""QueueLess - Sprint 01 (Customer, Staff, Admin modules). Run: python app.py"""
import os, sqlite3, secrets
from datetime import date
from functools import wraps
from flask import Flask, g, render_template, request, redirect, session, flash, abort
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__, template_folder=".")
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(16)
DB = os.path.join(os.path.dirname(__file__), "queueless.db")
AVG_MIN = 5

def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB); g.db.row_factory = sqlite3.Row
    return g.db

@app.teardown_appcontext
def close(_):
    if "db" in g: g.db.close()

def init_db():
    c = sqlite3.connect(DB)
    c.executescript("""
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT, email TEXT UNIQUE, password TEXT, role TEXT);
    CREATE TABLE IF NOT EXISTS services(id INTEGER PRIMARY KEY, name TEXT UNIQUE, is_open INTEGER DEFAULT 1);
    CREATE TABLE IF NOT EXISTS tokens(id INTEGER PRIMARY KEY, user_id INTEGER, service_id INTEGER, number INTEGER, status TEXT DEFAULT 'waiting', day TEXT);
    """)
    for n, e, p, r in [("Admin","admin@queueless.pk","admin123","admin"), ("Counter Staff","staff@queueless.pk","staff123","staff")]:
        c.execute("INSERT OR IGNORE INTO users(name,email,password,role) VALUES(?,?,?,?)", (n, e, generate_password_hash(p), r))
    for s in ["Fee Submission", "Student Affairs"]:
        c.execute("INSERT OR IGNORE INTO services(name) VALUES(?)", (s,))
    c.commit(); c.close()

@app.before_request
def csrf():
    session.setdefault("csrf", secrets.token_hex(16))
    if request.method == "POST" and request.form.get("csrf") != session["csrf"]:
        abort(400)

def role(r):
    def deco(f):
        @wraps(f)
        def w(*a, **k):
            if session.get("role") != r:
                flash("Please log in with the correct account."); return redirect("/login")
            return f(*a, **k)
        return w
    return deco

@app.route("/")
def home():
    return redirect({"admin":"/admin","staff":"/staff","customer":"/customer"}.get(session.get("role"), "/login"))

@app.route("/register", methods=["GET","POST"])
def register():
    if request.method == "POST":
        n, e, p = (request.form.get(k,"").strip() for k in ("name","email","password"))
        if not n or "@" not in e or len(p) < 6:
            flash("Enter name, valid email and password of 6+ characters.")
        else:
            try:
                db().execute("INSERT INTO users(name,email,password,role) VALUES(?,?,?,'customer')", (n, e.lower(), generate_password_hash(p)))
                db().commit(); flash("Account created. Please log in."); return redirect("/login")
            except sqlite3.IntegrityError:
                flash("This email is already registered.")
    return render_template("register.html")

@app.route("/login", methods=["GET","POST"])
def login():
    if request.method == "POST":
        u = db().execute("SELECT * FROM users WHERE email=?", (request.form.get("email","").strip().lower(),)).fetchone()
        if u and check_password_hash(u["password"], request.form.get("password","")):
            session.update(uid=u["id"], role=u["role"], name=u["name"]); return redirect("/")
        flash("Invalid email or password.")
    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear(); return redirect("/login")

@app.route("/customer")
@role("customer")
def customer():
    today = date.today().isoformat()
    t = db().execute("SELECT t.*, s.name service FROM tokens t JOIN services s ON s.id=t.service_id WHERE user_id=? AND day=? AND status IN ('waiting','serving')", (session["uid"], today)).fetchone()
    ahead = 0
    if t:
        ahead = db().execute("SELECT COUNT(*) FROM tokens WHERE service_id=? AND day=? AND status='waiting' AND number<?", (t["service_id"], today, t["number"])).fetchone()[0]
    services = db().execute("SELECT * FROM services WHERE is_open=1").fetchall()
    return render_template("customer.html", t=t, ahead=ahead, eta=ahead*AVG_MIN, services=services)

@app.post("/join/<int:sid>")
@role("customer")
def join(sid):
    today = date.today().isoformat(); c = db()
    c.execute("BEGIN IMMEDIATE")
    if c.execute("SELECT 1 FROM tokens WHERE user_id=? AND day=? AND status IN ('waiting','serving')", (session["uid"], today)).fetchone():
        flash("You already have an active token.")
    elif not c.execute("SELECT 1 FROM services WHERE id=? AND is_open=1", (sid,)).fetchone():
        flash("This queue is closed.")
    else:
        n = c.execute("SELECT COALESCE(MAX(number),0)+1 FROM tokens WHERE service_id=? AND day=?", (sid, today)).fetchone()[0]
        c.execute("INSERT INTO tokens(user_id,service_id,number,day) VALUES(?,?,?,?)", (session["uid"], sid, n, today))
    c.commit(); return redirect("/customer")

@app.post("/cancel/<int:tid>")
@role("customer")
def cancel(tid):
    db().execute("UPDATE tokens SET status='cancelled' WHERE id=? AND user_id=? AND status='waiting'", (tid, session["uid"])); db().commit()
    flash("Token cancelled."); return redirect("/customer")

@app.route("/staff")
@role("staff")
def staff():
    rows = db().execute("SELECT t.*, s.name service, u.name customer FROM tokens t JOIN services s ON s.id=t.service_id JOIN users u ON u.id=t.user_id WHERE day=? AND status IN ('waiting','serving') ORDER BY s.name, number", (date.today().isoformat(),)).fetchall()
    return render_template("staff.html", rows=rows, services=db().execute("SELECT * FROM services").fetchall())

@app.post("/next/<int:sid>")
@role("staff")
def call_next(sid):
    today = date.today().isoformat(); c = db()
    c.execute("BEGIN IMMEDIATE")
    if c.execute("SELECT 1 FROM tokens WHERE service_id=? AND day=? AND status='serving'", (sid, today)).fetchone():
        flash("Finish the current token first.")
    else:
        t = c.execute("SELECT id FROM tokens WHERE service_id=? AND day=? AND status='waiting' ORDER BY number LIMIT 1", (sid, today)).fetchone()
        if t: c.execute("UPDATE tokens SET status='serving' WHERE id=?", (t["id"],))
        else: flash("No customers waiting.")
    c.commit(); return redirect("/staff")

@app.post("/token/<int:tid>/<action>")
@role("staff")
def finish(tid, action):
    if action not in ("served","skipped"): abort(404)
    db().execute("UPDATE tokens SET status=? WHERE id=? AND status='serving'", (action, tid)); db().commit()
    return redirect("/staff")

@app.route("/admin")
@role("admin")
def admin():
    stats = db().execute("""SELECT s.id, s.name, s.is_open, COUNT(t.id) total,
      COALESCE(SUM(t.status='waiting'),0) waiting, COALESCE(SUM(t.status='served'),0) served
      FROM services s LEFT JOIN tokens t ON t.service_id=s.id AND t.day=? GROUP BY s.id""", (date.today().isoformat(),)).fetchall()
    return render_template("admin.html", stats=stats)

@app.post("/admin/add")
@role("admin")
def add_service():
    n = request.form.get("name","").strip()
    if not n: flash("Service name is required.")
    else:
        try: db().execute("INSERT INTO services(name) VALUES(?)", (n,)); db().commit()
        except sqlite3.IntegrityError: flash("Service already exists.")
    return redirect("/admin")

@app.post("/admin/toggle/<int:sid>")
@role("admin")
def toggle(sid):
    db().execute("UPDATE services SET is_open=1-is_open WHERE id=?", (sid,)); db().commit()
    return redirect("/admin")

init_db()
if __name__ == "__main__":
    app.run(port=5000)
