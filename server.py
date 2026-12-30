import os, json, io, secrets
from datetime import date, datetime
from functools import wraps
from flask import Flask, request, jsonify, session, render_template, send_file
import psycopg
from psycopg.rows import dict_row
from werkzeug.security import generate_password_hash, check_password_hash
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

app=Flask(__name__)
app.secret_key=os.getenv('SECRET_KEY') or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_HTTPONLY=True,SESSION_COOKIE_SAMESITE='Lax',SESSION_COOKIE_SECURE=os.getenv('RENDER')=='true')
DB=os.getenv('DATABASE_URL','')
BASE=json.loads(open(os.path.join(os.path.dirname(__file__),'data/base_dotation.json'),encoding='utf-8').read())

def db():
    if not DB: raise RuntimeError('DATABASE_URL manquant')
    return psycopg.connect(DB, row_factory=dict_row, sslmode='require' if 'render.com' in DB else 'prefer')
def init_db():
  with db() as c:
    c.execute('''CREATE TABLE IF NOT EXISTS users(id BIGSERIAL PRIMARY KEY, username TEXT UNIQUE NOT NULL, full_name TEXT NOT NULL, password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'preparateur', active BOOLEAN NOT NULL DEFAULT TRUE, created_at TIMESTAMPTZ DEFAULT now())''')
    c.execute('''CREATE TABLE IF NOT EXISTS services(id BIGSERIAL PRIMARY KEY, name TEXT UNIQUE NOT NULL, active BOOLEAN DEFAULT TRUE)''')
    c.execute('''CREATE TABLE IF NOT EXISTS articles(id BIGSERIAL PRIMARY KEY, code TEXT NOT NULL, name TEXT NOT NULL, UNIQUE(code,name))''')
    c.execute('''CREATE TABLE IF NOT EXISTS mappings(id BIGSERIAL PRIMARY KEY, barcode TEXT UNIQUE NOT NULL, service_id BIGINT REFERENCES services, article_id BIGINT REFERENCES articles, dotations JSONB NOT NULL DEFAULT '[0,0,0,0,0,0,0]')''')
    c.execute('''CREATE TABLE IF NOT EXISTS movements(id BIGSERIAL PRIMARY KEY, mapping_id BIGINT REFERENCES mappings, movement_type TEXT NOT NULL, movement_date DATE NOT NULL DEFAULT CURRENT_DATE, remaining INTEGER, quantity INTEGER NOT NULL, reason TEXT, created_by BIGINT REFERENCES users, created_at TIMESTAMPTZ DEFAULT now())''')
    c.execute('''CREATE TABLE IF NOT EXISTS deliveries(id BIGSERIAL PRIMARY KEY, mapping_id BIGINT REFERENCES mappings, delivery_date DATE NOT NULL DEFAULT CURRENT_DATE, quantity INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'a_preparer', created_by BIGINT REFERENCES users, validated_by BIGINT REFERENCES users, created_at TIMESTAMPTZ DEFAULT now())''')
    c.execute('''CREATE TABLE IF NOT EXISTS audit(id BIGSERIAL PRIMARY KEY, user_id BIGINT REFERENCES users, action TEXT NOT NULL, detail TEXT, created_at TIMESTAMPTZ DEFAULT now())''')
    admin=os.getenv('ADMIN_PASSWORD')
    if admin and not c.execute("SELECT 1 FROM users WHERE username='admin'").fetchone():
      c.execute("INSERT INTO users(username,full_name,password_hash,role) VALUES('admin','Administrateur GHNE',%s,'admin')",(generate_password_hash(admin),))
    if not c.execute('SELECT 1 FROM mappings LIMIT 1').fetchone():
      sm={}; am={}
      for x in BASE:
        service=x['service']; art=(x['article_code'],x['article_name'])
        if service not in sm: sm[service]=c.execute('INSERT INTO services(name) VALUES(%s) RETURNING id',(service,)).fetchone()['id']
        if art not in am: am[art]=c.execute('INSERT INTO articles(code,name) VALUES(%s,%s) ON CONFLICT(code,name) DO UPDATE SET name=EXCLUDED.name RETURNING id',art).fetchone()['id']
        c.execute('INSERT INTO mappings(barcode,service_id,article_id,dotations) VALUES(%s,%s,%s,%s) ON CONFLICT(barcode) DO NOTHING',(x['barcode'],sm[service],am[art],json.dumps(x['dotations'])))

def login_required(fn):
 @wraps(fn)
 def wrap(*a,**kw):
  if not session.get('uid'): return jsonify(error='Connexion requise'),401
  return fn(*a,**kw)
 return wrap
def admin_required(fn):
 @wraps(fn)
 def wrap(*a,**kw):
  if session.get('role')!='admin': return jsonify(error='Accès administrateur requis'),403
  return fn(*a,**kw)
 return wrap
@app.get('/')
def home():
    return render_template('index.html')
@app.get('/api/health')
def health():
    try:
        init_db()
        with db() as c:
            tables = c.execute("""
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = 'public'
                ORDER BY table_name
            """).fetchall()
        return jsonify(status='ok', tables=[x['table_name'] for x in tables])
    except Exception as e:
        app.logger.exception("ERREUR INITIALISATION BASE")
        return jsonify(status='error', detail=str(e)), 503
@app.post('/api/login')
def login():
 d=request.get_json() or {}
 with db() as c: u=c.execute('SELECT * FROM users WHERE username=%s AND active=TRUE',(str(d.get('username','')).strip(),)).fetchone()
 if not u or not check_password_hash(u['password_hash'],str(d.get('password',''))): return jsonify(error='Identifiant ou mot de passe incorrect'),401
 session.clear(); session.update(uid=u['id'],role=u['role'],name=u['full_name'])
 return {'name':u['full_name'],'role':u['role']}
@app.post('/api/logout')
def logout(): session.clear(); return {'ok':True}
@app.get('/api/me')
@login_required
def me(): return {'name':session['name'],'role':session['role']}
@app.get('/api/scan/<barcode>')
@login_required
def scan(barcode):
 with db() as c:
  x=c.execute('''SELECT m.id,m.barcode,m.dotations,s.name service,a.code article_code,a.name article_name FROM mappings m JOIN services s ON s.id=m.service_id JOIN articles a ON a.id=m.article_id WHERE m.barcode=%s AND s.active=TRUE''',(barcode,)).fetchone()
  if not x:return jsonify(error='Code-barres inconnu'),404
  day=date.today().weekday(); dot=x['dotations'][day]
  last=c.execute("SELECT remaining FROM movements WHERE mapping_id=%s AND movement_type='releve' AND movement_date=CURRENT_DATE ORDER BY id DESC LIMIT 1",(x['id'],)).fetchone()
  x['dotation']=dot; x['remaining']=last['remaining'] if last else None
  return x
@app.post('/api/releve')
@login_required
def releve():
 d=request.get_json() or {}; barcode=str(d.get('barcode','')).strip()
 try: remaining=max(0,int(d.get('remaining')))
 except: return jsonify(error='Quantité restante invalide'),400
 with db() as c:
  x=c.execute('SELECT m.id,m.dotations FROM mappings m WHERE barcode=%s',(barcode,)).fetchone()
  if not x:return jsonify(error='Code-barres inconnu'),404
  dot=int(x['dotations'][date.today().weekday()]); qty=max(0,dot-remaining)
  c.execute("INSERT INTO movements(mapping_id,movement_type,remaining,quantity,created_by) VALUES(%s,'releve',%s,%s,%s)",(x['id'],remaining,qty,session['uid']))
  if qty>0:
   c.execute("INSERT INTO deliveries(mapping_id,quantity,created_by) VALUES(%s,%s,%s)",(x['id'],qty,session['uid']))
  return {'dotation':dot,'remaining':remaining,'quantity':qty,'status':'a_preparer' if qty else 'aucun_complement'}
@app.post('/api/urgent')
@login_required
def urgent():
 d=request.get_json() or {}; barcode=str(d.get('barcode','')).strip()
 try: qty=int(d.get('quantity')); assert qty>0
 except: return jsonify(error='Quantité invalide'),400
 with db() as c:
  x=c.execute('SELECT id FROM mappings WHERE barcode=%s',(barcode,)).fetchone()
  if not x:return jsonify(error='Code-barres inconnu'),404
  c.execute("INSERT INTO movements(mapping_id,movement_type,quantity,reason,created_by) VALUES(%s,'urgent',%s,%s,%s)",(x['id'],qty,str(d.get('reason',''))[:500],session['uid']))
  c.execute("INSERT INTO deliveries(mapping_id,quantity,created_by) VALUES(%s,%s,%s)",(x['id'],qty,session['uid']))
 return {'ok':True}
@app.get('/api/deliveries')
@login_required
def deliveries():
 with db() as c: rows=c.execute("SELECT d.id,d.quantity,d.status,s.name service,a.code article_code,a.name article_name,d.delivery_date FROM deliveries d JOIN mappings m ON m.id=d.mapping_id JOIN services s ON s.id=m.service_id JOIN articles a ON a.id=m.article_id WHERE d.delivery_date=CURRENT_DATE ORDER BY s.name,a.name,d.id").fetchall()
 return jsonify(rows)
@app.post('/api/deliveries/<int:did>/validate')
@login_required
def validate(did):
 with db() as c:
  x=c.execute('SELECT id FROM deliveries WHERE id=%s',(did,)).fetchone()
  if not x:return jsonify(error='Livraison introuvable'),404
  c.execute("UPDATE deliveries SET status='livre',validated_by=%s WHERE id=%s",(session['uid'],did))
 return {'ok':True}
@app.get('/api/preparation.pdf')
@login_required
def preparation_pdf():
 with db() as c: rows=c.execute("SELECT s.name service,a.code article_code,a.name article_name,SUM(d.quantity) quantity FROM deliveries d JOIN mappings m ON m.id=d.mapping_id JOIN services s ON s.id=m.service_id JOIN articles a ON a.id=m.article_id WHERE d.delivery_date=CURRENT_DATE AND d.status='a_preparer' GROUP BY s.name,a.code,a.name ORDER BY s.name,a.name").fetchall()
 out=io.BytesIO(); p=canvas.Canvas(out,pagesize=A4); w,h=A4; y=h-48
 p.setFont('Helvetica-Bold',16);p.drawString(40,y,'GHNE - Préparation lingerie');y-=28
 p.setFont('Helvetica',9);p.drawString(40,y,'Date : '+date.today().strftime('%d/%m/%Y'));y-=28
 current=None; total=0
 for r in rows:
  if r['service']!=current:
   if y<70:p.showPage();y=h-48
   current=r['service'];p.setFont('Helvetica-Bold',11);p.drawString(40,y,current[:85]);y-=18
  p.setFont('Helvetica',9);p.drawString(48,y,f"{r['article_code']} - {r['article_name'][:58]}");p.drawRightString(w-45,y,str(r['quantity']));y-=14;total+=r['quantity']
  if y<55:p.showPage();y=h-48
 p.setFont('Helvetica-Bold',11);p.drawString(40,max(y-10,40),f'TOTAL À PRÉPARER : {total}')
 p.save();out.seek(0);return send_file(out,mimetype='application/pdf',as_attachment=True,download_name='preparation_lingerie.pdf')
@app.get('/api/admin/services')
@login_required
@admin_required
def admin_services():
 with db() as c:return jsonify(c.execute('SELECT id,name,active FROM services ORDER BY name').fetchall())
@app.post('/api/admin/services')
@login_required
@admin_required
def save_service():
 d=request.get_json() or {}; name=str(d.get('name','')).strip()
 if not name:return jsonify(error='Nom obligatoire'),400
 with db() as c:
  c.execute('INSERT INTO services(name) VALUES(%s) ON CONFLICT(name) DO NOTHING',(name,));c.execute('INSERT INTO audit(user_id,action,detail) VALUES(%s,%s,%s)',(session['uid'],'service_ajout',name))
 return {'ok':True}
@app.get('/api/admin/users')
@login_required
@admin_required
def admin_users():
 with db() as c:return jsonify(c.execute('SELECT id,username,full_name,role,active FROM users ORDER BY full_name').fetchall())
@app.post('/api/admin/users')
@login_required
@admin_required
def save_user():
 d=request.get_json() or {}; username=str(d.get('username','')).strip(); password=str(d.get('password',''))
 if not username or len(password)<10:return jsonify(error='Identifiant obligatoire et mot de passe de 10 caractères minimum'),400
 role='admin' if d.get('role')=='admin' else 'preparateur'
 with db() as c:c.execute('INSERT INTO users(username,full_name,password_hash,role) VALUES(%s,%s,%s,%s)',(username,str(d.get('full_name',username)),generate_password_hash(password),role))
 return {'ok':True}
@app.get('/api/admin/stats')
@login_required
@admin_required
def stats():
 with db() as c:
  return jsonify(c.execute("SELECT s.name service,a.code article_code,a.name article_name,COALESCE(SUM(d.quantity),0) quantity FROM deliveries d JOIN mappings m ON m.id=d.mapping_id JOIN services s ON s.id=m.service_id JOIN articles a ON a.id=m.article_id WHERE d.delivery_date>=date_trunc('month',CURRENT_DATE)::date GROUP BY s.name,a.code,a.name ORDER BY s.name,a.name").fetchall())

init_db()

if __name__=='__main__':
 app.run(host='0.0.0.0',port=int(os.getenv('PORT',5000)))
