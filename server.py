import os, json, io, csv, secrets, hashlib, urllib.request, urllib.error
from datetime import date, datetime, timedelta
from functools import wraps
from collections import defaultdict
from flask import Flask, request, jsonify, session, render_template, send_file
import psycopg
from psycopg.rows import dict_row
from werkzeug.security import generate_password_hash, check_password_hash
from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfgen import canvas
from reportlab.lib import colors
from openpyxl import Workbook, load_workbook

app = Flask(__name__)
app.secret_key = os.getenv('SECRET_KEY') or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax', SESSION_COOKIE_SECURE=True, MAX_CONTENT_LENGTH=15*1024*1024)
DB = os.getenv('DATABASE_URL', '')
BASE_PATH = os.path.join(os.path.dirname(__file__), 'data', 'base_dotation.json')
with open(BASE_PATH, encoding='utf-8') as f:
    BASE = json.load(f)
DAYS = ['Lun.', 'Mar.', 'Mer.', 'Jeu.', 'Ven.', 'Sam.', 'Dim.']


def db():
    if not DB:
        raise RuntimeError('DATABASE_URL manquant dans Render')
    return psycopg.connect(DB, row_factory=dict_row, sslmode='require' if 'render.com' in DB else 'prefer')


def init_db():
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS users(
            id BIGSERIAL PRIMARY KEY, username TEXT UNIQUE NOT NULL, full_name TEXT NOT NULL,
            password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'preparateur',
            active BOOLEAN NOT NULL DEFAULT TRUE, created_at TIMESTAMPTZ DEFAULT now())''')
        c.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS email TEXT')
        c.execute('ALTER TABLE services ADD COLUMN IF NOT EXISTS uf TEXT')
        c.execute('''CREATE TABLE IF NOT EXISTS services(id BIGSERIAL PRIMARY KEY, name TEXT UNIQUE NOT NULL, active BOOLEAN DEFAULT TRUE)''')
        c.execute('''CREATE TABLE IF NOT EXISTS articles(id BIGSERIAL PRIMARY KEY, code TEXT NOT NULL, name TEXT NOT NULL, UNIQUE(code,name))''')
        c.execute('''CREATE TABLE IF NOT EXISTS mappings(id BIGSERIAL PRIMARY KEY, barcode TEXT UNIQUE NOT NULL,
            service_id BIGINT REFERENCES services, article_id BIGINT REFERENCES articles,
            dotations JSONB NOT NULL DEFAULT '[0,0,0,0,0,0,0]')''')
        c.execute('''CREATE TABLE IF NOT EXISTS movements(id BIGSERIAL PRIMARY KEY, mapping_id BIGINT REFERENCES mappings,
            movement_type TEXT NOT NULL, movement_date DATE NOT NULL DEFAULT CURRENT_DATE, remaining INTEGER,
            quantity INTEGER NOT NULL, reason TEXT, created_by BIGINT REFERENCES users, created_at TIMESTAMPTZ DEFAULT now())''')
        c.execute('''CREATE TABLE IF NOT EXISTS deliveries(id BIGSERIAL PRIMARY KEY, mapping_id BIGINT REFERENCES mappings,
            delivery_date DATE NOT NULL DEFAULT CURRENT_DATE, quantity INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'livre', created_by BIGINT REFERENCES users,
            validated_by BIGINT REFERENCES users, created_at TIMESTAMPTZ DEFAULT now())''')
        c.execute('''CREATE TABLE IF NOT EXISTS audit(id BIGSERIAL PRIMARY KEY, user_id BIGINT REFERENCES users,
            action TEXT NOT NULL, detail TEXT, created_at TIMESTAMPTZ DEFAULT now())''')
        c.execute('''CREATE TABLE IF NOT EXISTS password_resets(id BIGSERIAL PRIMARY KEY, user_id BIGINT REFERENCES users ON DELETE CASCADE,
            token_hash TEXT NOT NULL, expires_at TIMESTAMPTZ NOT NULL, used BOOLEAN NOT NULL DEFAULT FALSE, created_at TIMESTAMPTZ DEFAULT now())''')
        admin = os.getenv('ADMIN_PASSWORD')
        admin_username = os.getenv('ADMIN_USERNAME', 'admin')
        if admin and not c.execute('SELECT 1 FROM users WHERE username=%s',(admin_username,)).fetchone():
            c.execute("INSERT INTO users(username,full_name,password_hash,role,email) VALUES(%s,'Administrateur GHNE',%s,'admin',%s)",
                      (admin_username, generate_password_hash(admin), os.getenv('ADMIN_EMAIL')))
        elif admin and os.getenv('ADMIN_EMAIL'):
            c.execute('UPDATE users SET email=COALESCE(email,%s) WHERE username=%s',(os.getenv('ADMIN_EMAIL'),admin_username))
        # Importer les associations Excel manquantes à chaque démarrage, sans écraser
        # les dotations déjà modifiées ni les associations déjà présentes en base.
        for x in BASE:
            sid = c.execute('INSERT INTO services(name) VALUES(%s) ON CONFLICT(name) DO UPDATE SET name=EXCLUDED.name RETURNING id', (x['service'],)).fetchone()['id']
            aid = c.execute('INSERT INTO articles(code,name) VALUES(%s,%s) ON CONFLICT(code,name) DO UPDATE SET name=EXCLUDED.name RETURNING id', (x['article_code'],x['article_name'])).fetchone()['id']
            c.execute('INSERT INTO mappings(barcode,service_id,article_id,dotations) VALUES(%s,%s,%s,%s) ON CONFLICT(barcode) DO NOTHING',
                      (x['barcode'],sid,aid,json.dumps(x['dotations'])))


def login_required(fn):
    @wraps(fn)
    def wrap(*a, **kw):
        if not session.get('uid'):
            return jsonify(error='Connexion requise'), 401
        return fn(*a, **kw)
    return wrap


def admin_required(fn):
    @wraps(fn)
    def wrap(*a, **kw):
        if session.get('role') != 'admin':
            return jsonify(error='Accès administrateur requis'), 403
        return fn(*a, **kw)
    return wrap


def audit(c, action, detail=''):
    c.execute('INSERT INTO audit(user_id,action,detail) VALUES(%s,%s,%s)', (session.get('uid'), action, str(detail)[:1000]))


def send_reset_email(email, code):
    api_key = os.getenv('BREVO_API_KEY')
    sender = os.getenv('BREVO_SENDER_EMAIL') or os.getenv('MAIL_FROM')
    if not api_key or not sender:
        raise RuntimeError('Configuration mail manquante : définir BREVO_API_KEY et BREVO_SENDER_EMAIL dans Render.')
    payload = {
        'sender': {'name': 'GHNE - Préparation lingerie', 'email': sender},
        'to': [{'email': email}],
        'subject': 'Code de réinitialisation de votre mot de passe',
        'textContent': f'Votre code de réinitialisation est : {code}\nIl est valable 15 minutes. Si vous n’êtes pas à l’origine de cette demande, ignorez ce message.'
    }
    req = urllib.request.Request('https://api.brevo.com/v3/smtp/email', data=json.dumps(payload).encode(),
        headers={'accept':'application/json','api-key':api_key,'content-type':'application/json'}, method='POST')
    try:
        urllib.request.urlopen(req, timeout=15).read()
    except urllib.error.HTTPError as e:
        raise RuntimeError('Brevo a refusé l’envoi du mail : ' + e.read().decode('utf-8','ignore')[:300])


@app.get('/')
def home():
    return render_template('index.html')

@app.get('/api/health')
def health():
    try:
        init_db()
        with db() as c:
            tables = c.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public' ORDER BY table_name").fetchall()
        return jsonify(status='ok', tables=[x['table_name'] for x in tables], imported_base=len(BASE))
    except Exception as e:
        app.logger.exception('Health/init DB')
        return jsonify(status='error', detail=str(e)), 503

@app.post('/api/login')
def login():
    d=request.get_json() or {}
    with db() as c:
        u=c.execute('SELECT * FROM users WHERE username=%s AND active=TRUE',(str(d.get('username','')).strip(),)).fetchone()
    if not u or not check_password_hash(u['password_hash'],str(d.get('password',''))):
        return jsonify(error='Identifiant ou mot de passe incorrect'),401
    session.clear(); session.update(uid=u['id'],role=u['role'],name=u['full_name'])
    return {'name':u['full_name'],'role':u['role']}

@app.post('/api/logout')
def logout():
    session.clear(); return {'ok':True}

@app.get('/api/me')
@login_required
def me():
    return {'name':session['name'],'role':session['role']}

@app.post('/api/password/forgot')
def forgot_password():
    d=request.get_json() or {}; identity=str(d.get('identity','')).strip()
    if not identity: return jsonify(error='Saisis ton identifiant ou ton adresse mail.'),400
    with db() as c:
        u=c.execute('SELECT id,email FROM users WHERE active=TRUE AND (username=%s OR lower(email)=lower(%s))',(identity,identity)).fetchone()
        # Réponse volontairement neutre pour ne pas révéler l'existence d'un compte.
        if not u or not u['email']:
            return {'ok':True,'message':'Si un compte avec une adresse mail est associé, un code sera envoyé.'}
        code=f'{secrets.randbelow(1000000):06d}'; digest=hashlib.sha256(code.encode()).hexdigest()
        c.execute('UPDATE password_resets SET used=TRUE WHERE user_id=%s AND used=FALSE',(u['id'],))
        c.execute('INSERT INTO password_resets(user_id,token_hash,expires_at) VALUES(%s,%s,now()+interval \'15 minutes\')',(u['id'],digest))
        email=u['email']
    try:
        send_reset_email(email,code)
    except Exception as e:
        app.logger.exception('Envoi code reset')
        return jsonify(error=str(e)),503
    return {'ok':True,'message':'Un code de réinitialisation vient d’être envoyé si l’adresse est bien associée au compte.'}

@app.post('/api/password/reset')
def reset_password():
    d=request.get_json() or {}; identity=str(d.get('identity','')).strip(); code=str(d.get('code','')).strip(); password=str(d.get('password',''))
    if len(password)<4: return jsonify(error='Le nouveau mot de passe doit contenir au moins 4 caractères.'),400
    digest=hashlib.sha256(code.encode()).hexdigest()
    with db() as c:
        u=c.execute('SELECT id FROM users WHERE active=TRUE AND (username=%s OR lower(email)=lower(%s))',(identity,identity)).fetchone()
        if not u: return jsonify(error='Code invalide ou expiré.'),400
        token=c.execute('SELECT id FROM password_resets WHERE user_id=%s AND token_hash=%s AND used=FALSE AND expires_at>now() ORDER BY id DESC LIMIT 1',(u['id'],digest)).fetchone()
        if not token: return jsonify(error='Code invalide ou expiré.'),400
        c.execute('UPDATE users SET password_hash=%s WHERE id=%s',(generate_password_hash(password),u['id']))
        c.execute('UPDATE password_resets SET used=TRUE WHERE id=%s',(token['id'],))
    return {'ok':True,'message':'Mot de passe réinitialisé. Tu peux te connecter.'}

@app.get('/api/scan/<barcode>')
@login_required
def scan(barcode):
    with db() as c:
        x=c.execute('''SELECT m.id,m.barcode,m.dotations,s.name service,s.uf,a.code article_code,a.name article_name
            FROM mappings m JOIN services s ON s.id=m.service_id JOIN articles a ON a.id=m.article_id
            WHERE m.barcode=%s AND s.active=TRUE''',(barcode,)).fetchone()
        if not x:return jsonify(error='Code-barres inconnu'),404
        dot=int(x['dotations'][date.today().weekday()])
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
        x=c.execute('SELECT m.id,m.dotations FROM mappings m JOIN services s ON s.id=m.service_id WHERE m.barcode=%s AND s.active=TRUE',(barcode,)).fetchone()
        if not x:return jsonify(error='Code-barres inconnu'),404
        dot=int(x['dotations'][date.today().weekday()]); qty=max(0,dot-remaining)
        c.execute("INSERT INTO movements(mapping_id,movement_type,remaining,quantity,created_by) VALUES(%s,'releve',%s,%s,%s)",(x['id'],remaining,qty,session['uid']))
        if qty>0: c.execute("INSERT INTO deliveries(mapping_id,quantity,created_by,status) VALUES(%s,%s,%s,'livre')",(x['id'],qty,session['uid']))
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
        c.execute("INSERT INTO deliveries(mapping_id,quantity,created_by,status) VALUES(%s,%s,%s,'livre')",(x['id'],qty,session['uid']))
    return {'ok':True}

@app.get('/api/deliveries')
@login_required
def deliveries():
    day=request.args.get('date',date.today().isoformat())
    with db() as c:
        rows=c.execute("""SELECT d.id,d.quantity,d.status,s.name service,a.code article_code,a.name article_name,d.delivery_date
            FROM deliveries d JOIN mappings m ON m.id=d.mapping_id JOIN services s ON s.id=m.service_id JOIN articles a ON a.id=m.article_id
            WHERE d.delivery_date=%s ORDER BY s.name,a.name,d.id""",(day,)).fetchall()
    return jsonify(rows)

@app.post('/api/deliveries/<int:did>/validate')
@login_required
def validate(did):
    with db() as c:
        x=c.execute('SELECT id FROM deliveries WHERE id=%s',(did,)).fetchone()
        if not x:return jsonify(error='Livraison introuvable'),404
        c.execute("UPDATE deliveries SET status='livre',validated_by=%s WHERE id=%s",(session['uid'],did))
    return {'ok':True}

@app.get('/api/admin/services')
@login_required
@admin_required
def admin_services():
    with db() as c:return jsonify(c.execute('SELECT id,name,uf,active FROM services WHERE active=TRUE ORDER BY name').fetchall())

@app.get('/api/admin/users')
@login_required
@admin_required
def admin_users():
    with db() as c:return jsonify(c.execute('SELECT id,username,full_name,email,role,active FROM users ORDER BY full_name').fetchall())

@app.post('/api/admin/users')
@login_required
@admin_required
def save_user():
    d=request.get_json() or {}; username=str(d.get('username','')).strip(); password=str(d.get('password','')); full_name=str(d.get('full_name',username)).strip(); email=str(d.get('email','')).strip() or None
    if not username or len(password)<(10 if d.get('role')=='admin' else 4):return jsonify(error='Mot de passe de 4 caractères minimum pour les préparateurs et 10 pour les administrateurs'),400
    role='admin' if d.get('role')=='admin' else 'preparateur'
    with db() as c:
        c.execute('INSERT INTO users(username,full_name,email,password_hash,role) VALUES(%s,%s,%s,%s,%s)',(username,full_name,email,generate_password_hash(password),role))
        audit(c,'utilisateur_ajout',username)
    return {'ok':True}

@app.get('/api/admin/mappings')
@login_required
@admin_required
def admin_mappings():
    q=str(request.args.get('q','')).strip()
    with db() as c:
        rows=c.execute('''SELECT m.id,m.barcode,m.dotations,s.name service,s.uf,a.code article_code,a.name article_name
            FROM mappings m JOIN services s ON s.id=m.service_id JOIN articles a ON a.id=m.article_id
            WHERE (%s='' OR m.barcode ILIKE %s OR s.name ILIKE %s OR s.uf ILIKE %s OR a.code ILIKE %s OR a.name ILIKE %s)
            ORDER BY s.name,a.name LIMIT 1000''',(q,'%'+q+'%','%'+q+'%','%'+q+'%','%'+q+'%','%'+q+'%')).fetchall()
    return jsonify(rows)

@app.post('/api/admin/mappings')
@login_required
@admin_required
def save_mapping():
    d=request.get_json() or {}
    barcode=str(d.get('barcode','')).strip() or ('GHNE'+secrets.token_hex(7).upper()); service=str(d.get('service','')).strip(); code=str(d.get('article_code','')).strip(); label=str(d.get('article_name','')).strip()
    if not all([barcode,service,code,label]): return jsonify(error='Code-barres, service, code article et désignation sont obligatoires.'),400
    try:
        dotations=[max(0,int(d.get('dotations',{}).get(k,0) or 0)) for k in ['lun','mar','mer','jeu','ven','sam','dim']]
    except Exception: return jsonify(error='Les dotations doivent être des nombres entiers positifs.'),400
    with db() as c:
        sid=c.execute('INSERT INTO services(name) VALUES(%s) ON CONFLICT(name) DO UPDATE SET name=EXCLUDED.name RETURNING id',(service,)).fetchone()['id']
        aid=c.execute('INSERT INTO articles(code,name) VALUES(%s,%s) ON CONFLICT(code,name) DO UPDATE SET name=EXCLUDED.name RETURNING id',(code,label)).fetchone()['id']
        c.execute('''INSERT INTO mappings(barcode,service_id,article_id,dotations) VALUES(%s,%s,%s,%s)
            ON CONFLICT(barcode) DO UPDATE SET service_id=EXCLUDED.service_id,article_id=EXCLUDED.article_id,dotations=EXCLUDED.dotations''',(barcode,sid,aid,json.dumps(dotations)))
        audit(c,'association_article_modifiee',barcode+' · '+service+' · '+code)
    return {'ok':True}

@app.post('/api/admin/services')
@login_required
@admin_required
def save_service():
    d=request.get_json() or {}; name=str(d.get('name','')).strip()
    if not name:return jsonify(error='Nom obligatoire'),400
    with db() as c:
        sid=d.get('id');uf=str(d.get('uf','')).strip() or None
        if sid:c.execute('UPDATE services SET name=%s,uf=%s,active=TRUE WHERE id=%s',(name,uf,sid))
        else:c.execute('INSERT INTO services(name,uf,active) VALUES(%s,%s,TRUE) ON CONFLICT(name) DO UPDATE SET uf=EXCLUDED.uf,active=TRUE',(name,uf))
        audit(c,'service_enregistre',name)
    return {'ok':True}

@app.post('/api/admin/import')
@login_required
@admin_required
def import_data():
    file=request.files.get('file')
    if not file:return jsonify(error='Sélectionne un fichier Excel ou CSV.'),400
    name=file.filename.lower(); records=[]
    try:
        raw=file.read()
        if name.endswith('.csv'):
            text=raw.decode('utf-8-sig'); dialect=csv.Sniffer().sniff(text[:4096], delimiters=';,\t')
            for r in csv.DictReader(io.StringIO(text),dialect=dialect): records.append(r)
            def pick(r,*keys):
                norm={str(k).strip().lower():v for k,v in r.items()}
                for k in keys:
                    if k in norm:return norm[k]
                return None
            normalized=[]
            for r in records:
                normalized.append({'barcode':pick(r,'code barre','barcode'),'service':pick(r,'compte client','service'),'article_code':pick(r,'code article','article_code'),'article_name':pick(r,'designation article','libelle article','article_name'),'dotations':[pick(r,d.lower()) for d in ['Lun.','Mar.','Mer.','Jeu.','Ven.','Sam.','Dim.']]})
            records=normalized
        elif name.endswith('.xlsx') or name.endswith('.xlsm'):
            wb=load_workbook(io.BytesIO(raw),data_only=True,read_only=True); ws=wb['Base Dotation'] if 'Base Dotation' in wb.sheetnames else wb.active
            header_row=None
            for i,row in enumerate(ws.iter_rows(values_only=True),start=1):
                if row and str(row[0]).strip().lower()=='code barre':header_row=i;break
            if not header_row:raise ValueError('En-têtes introuvables. Le fichier doit contenir Code Barre, Compte client, Code Article et Designation Article.')
            for vals in ws.iter_rows(min_row=header_row+1,values_only=True):
                if vals[0]: records.append({'barcode':vals[0],'service':vals[2],'article_code':vals[3],'article_name':vals[4],'dotations':list(vals[5:12])})
        else: return jsonify(error='Format accepté : .xlsx, .xlsm ou .csv.'),400
        count=0
        with db() as c:
            for r in records:
                barcode=str(r.get('barcode') or '').strip().replace('.0',''); service=str(r.get('service') or '').strip(); code=str(r.get('article_code') or '').strip(); label=str(r.get('article_name') or '').strip()
                if not all([barcode,service,code,label]):continue
                ds=r.get('dotations') or [0]*7; ds=[max(0,int(float(v or 0))) for v in list(ds)[:7]]; ds += [0]*(7-len(ds))
                sid=c.execute('INSERT INTO services(name) VALUES(%s) ON CONFLICT(name) DO UPDATE SET name=EXCLUDED.name RETURNING id',(service,)).fetchone()['id']
                aid=c.execute('INSERT INTO articles(code,name) VALUES(%s,%s) ON CONFLICT(code,name) DO UPDATE SET name=EXCLUDED.name RETURNING id',(code,label)).fetchone()['id']
                c.execute('''INSERT INTO mappings(barcode,service_id,article_id,dotations) VALUES(%s,%s,%s,%s)
                    ON CONFLICT(barcode) DO UPDATE SET service_id=EXCLUDED.service_id,article_id=EXCLUDED.article_id,dotations=EXCLUDED.dotations''',(barcode,sid,aid,json.dumps(ds)))
                count+=1
            audit(c,'import_excel_csv',f'{count} lignes importées depuis {file.filename}')
        return {'ok':True,'imported':count,'message':f'{count} associations importées ou mises à jour.'}
    except Exception as e:
        app.logger.exception('Import fichier')
        return jsonify(error=f'Import impossible : {e}'),400

@app.get('/api/admin/export.csv')
@login_required
@admin_required
def export_csv():
    with db() as c:
        rows=c.execute('''SELECT m.barcode,s.name service,a.code article_code,a.name article_name,m.dotations
            FROM mappings m JOIN services s ON s.id=m.service_id JOIN articles a ON a.id=m.article_id ORDER BY s.name,a.name''').fetchall()
    out=io.StringIO(); w=csv.writer(out,delimiter=';'); w.writerow(['Code Barre','Compte client','Code Article','Designation Article']+DAYS)
    for r in rows:w.writerow([r['barcode'],r['service'],r['article_code'],r['article_name']]+list(r['dotations']))
    data=io.BytesIO(('\ufeff'+out.getvalue()).encode('utf-8')); data.seek(0)
    return send_file(data,mimetype='text/csv; charset=utf-8',as_attachment=True,download_name='base_dotation_lingerie.csv')

@app.get('/api/admin/export.xlsx')
@login_required
@admin_required
def export_xlsx():
    with db() as c: rows=c.execute('''SELECT m.barcode,s.name service,a.code article_code,a.name article_name,m.dotations FROM mappings m JOIN services s ON s.id=m.service_id JOIN articles a ON a.id=m.article_id ORDER BY s.name,a.name''').fetchall()
    wb=Workbook(); ws=wb.active; ws.title='Base Dotation'; ws.append(['Code Barre','Compte client','Code Article','Designation Article']+DAYS)
    for r in rows:ws.append([r['barcode'],r['service'],r['article_code'],r['article_name']]+list(r['dotations']))
    out=io.BytesIO(); wb.save(out); out.seek(0)
    return send_file(out,mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',as_attachment=True,download_name='base_dotation_lingerie.xlsx')

@app.get('/api/admin/stats')
@login_required
@admin_required
def stats():
    start=request.args.get('start',date.today().replace(day=1).isoformat()); end=request.args.get('end',date.today().isoformat())
    with db() as c:
        rows=c.execute('''SELECT s.name service,a.code article_code,a.name article_name,
            COALESCE(SUM(d.quantity),0)::int ordered,
            COALESCE(SUM(d.quantity) FILTER (WHERE d.status='livre'),0)::int delivered,
            COUNT(DISTINCT d.id)::int deliveries
            FROM deliveries d JOIN mappings m ON m.id=d.mapping_id JOIN services s ON s.id=m.service_id JOIN articles a ON a.id=m.article_id
            WHERE d.delivery_date BETWEEN %s AND %s GROUP BY s.name,a.code,a.name ORDER BY s.name,a.name''',(start,end)).fetchall()
        logs=c.execute('''SELECT s.name service,a.code article_code,a.name article_name,
            COALESCE(SUM(mv.quantity),0)::int consumption,COALESCE(AVG(mv.remaining),0)::numeric(10,1) average_remaining,COUNT(*)::int readings
            FROM movements mv JOIN mappings m ON m.id=mv.mapping_id JOIN services s ON s.id=m.service_id JOIN articles a ON a.id=m.article_id
            WHERE mv.movement_type='releve' AND mv.movement_date BETWEEN %s AND %s
            GROUP BY s.name,a.code,a.name ORDER BY s.name,a.name''',(start,end)).fetchall()
    return jsonify(deliveries=rows,consumption=logs,start=start,end=end)

@app.get('/api/admin/history')
@login_required
@admin_required
def history():
    start=request.args.get('start',date.today().replace(day=1).isoformat()); end=request.args.get('end',date.today().isoformat())
    with db() as c:
        rows=c.execute('''SELECT mv.id,mv.movement_date,mv.movement_type,mv.remaining,mv.quantity,mv.reason,u.full_name,s.name service,a.code article_code,a.name article_name,m.barcode
            FROM movements mv JOIN mappings m ON m.id=mv.mapping_id JOIN services s ON s.id=m.service_id JOIN articles a ON a.id=m.article_id
            LEFT JOIN users u ON u.id=mv.created_by WHERE mv.movement_date BETWEEN %s AND %s ORDER BY mv.created_at DESC LIMIT 2000''',(start,end)).fetchall()
    return jsonify(rows)

def date_range():
    start=request.args.get('start') or request.args.get('date') or date.today().isoformat()
    end=request.args.get('end') or start
    try:
        a=date.fromisoformat(start);b=date.fromisoformat(end)
        if a>b or (b-a).days>3660:raise ValueError()
    except ValueError:return None
    return start,end

def matrix_rows(start,end):
    with db() as c:
        rows=c.execute("""SELECT s.id service_id,s.name service,s.uf,a.code article_code,a.name article_name,
            SUM(d.quantity)::int quantity FROM deliveries d JOIN mappings m ON m.id=d.mapping_id
            JOIN services s ON s.id=m.service_id JOIN articles a ON a.id=m.article_id
            WHERE d.delivery_date BETWEEN %s AND %s
            GROUP BY s.id,s.name,s.uf,a.code,a.name ORDER BY s.name,a.name""",(start,end)).fetchall()
    return rows

@app.get('/api/matrix')
@login_required
def matrix_data():
    period=date_range()
    if not period:return jsonify(error='Période invalide'),400
    return jsonify(rows=matrix_rows(*period),start=period[0],end=period[1])

@app.get('/api/preparation.csv')
@login_required
def preparation_csv():
    period=date_range()
    if not period:return jsonify(error='Période invalide'),400
    rows=matrix_rows(*period)
    services=sorted({(r['service_id'],r['service'],r['uf']) for r in rows},key=lambda x:x[1])
    articles=sorted({(r['article_code'],r['article_name']) for r in rows},key=lambda x:(x[1],x[0]))
    quantities=defaultdict(int)
    for r in rows:quantities[(r['service_id'],r['article_code'],r['article_name'])]+=r['quantity']
    out=io.StringIO();w=csv.writer(out,delimiter=';')
    w.writerow(['Période du',period[0],'au',period[1]])
    w.writerow(['Service','UF']+[code+' - '+name for code,name in articles])
    for sid,service,uf in services:w.writerow([service,uf or '']+[quantities[(sid,code,name)] or '' for code,name in articles])
    w.writerow(['TOTAL','']+[sum(quantities[(sid,code,name)] for sid,_,_ in services) for code,name in articles])
    data=io.BytesIO(('\ufeff'+out.getvalue()).encode('utf-8'));data.seek(0)
    return send_file(data,mimetype='text/csv',as_attachment=True,download_name='lingerie_livraisons_'+period[0]+'_'+period[1]+'.csv')

@app.get('/api/preparation.pdf')
@login_required
def preparation_pdf():
    period=date_range()
    if not period:return jsonify(error='Période invalide'),400
    return matrix_pdf(matrix_rows(*period),*period)

def matrix_pdf(rows,start,end):
    # A4 landscape. All services included, with a new page only if the matrix cannot fit legibly.
    from reportlab.lib.utils import simpleSplit
    from reportlab.pdfbase.pdfmetrics import stringWidth
    services=sorted({(r['service_id'],r['service'],r['uf']) for r in rows},key=lambda x:x[1])
    articles=sorted({(r['article_code'],r['article_name']) for r in rows},key=lambda x:(x[1],x[0]))
    quantities=defaultdict(int)
    for r in rows:quantities[(r['service_id'],r['article_code'],r['article_name'])]+=r['quantity']
    out=io.BytesIO();pdf=canvas.Canvas(out,pagesize=landscape(A4));w,h=landscape(A4)
    navy=colors.HexColor('#173B60');red=colors.HexColor('#FCE7E7');light=colors.HexColor('#F1F5F9');border=colors.HexColor('#DCE5EE')
    left=24;right=24;labelw=207;available=w-left-right-labelw
    # If the list is too wide, split article columns across pages; never silently omit services.
    cols_per_page= min(20,max(1,len(articles)))
    chunks=[articles[i:i+cols_per_page] for i in range(0,len(articles),cols_per_page)] or [[]]
    for page,chunk in enumerate(chunks,1):
        cw=available/max(1,len(chunk));rowh=min(15,(h-205)/max(1,len(services)+1));font=max(5,min(8,cw/2.8))
        pdf.setFillColor(navy);pdf.rect(0,h-62,w,62,stroke=0,fill=1)
        pdf.setFillColor(colors.white);pdf.setFont('Helvetica-Bold',16);pdf.drawString(left,h-27,'GHNE  |  LIVRAISONS DE LINGERIE')
        pdf.setFont('Helvetica',9);pdf.drawString(left,h-46,'Du '+date.fromisoformat(start).strftime('%d/%m/%Y')+' au '+date.fromisoformat(end).strftime('%d/%m/%Y')+'   |   Quantités livrées par service et article')
        pdf.drawRightString(w-right,h-46,f'Page {page}/{len(chunks)}')
        y=h-151
        pdf.setFillColor(light);pdf.rect(left,y-7,w-left-right,86,fill=1,stroke=0)
        pdf.setFillColor(navy);pdf.setFont('Helvetica-Bold',9);pdf.drawString(left+6,y,'SERVICE / UF')
        for i,(code,name) in enumerate(chunk):
            x=left+labelw+(i+.5)*cw
            pdf.saveState();pdf.translate(x,y+3);pdf.rotate(60);pdf.setFont('Helvetica-Bold',min(7.5,font));pdf.setFillColor(navy);pdf.drawString(0,0,str(code)+'  '+str(name)[:24]);pdf.restoreState()
        y-=14
        for idx,(sid,service,uf) in enumerate(services):
            if y-rowh<35:
                # This should only occur for unusually large numbers of services; retain every row.
                pdf.showPage();y=h-60
            pdf.setFillColor(colors.white if idx%2 else light);pdf.rect(left,y-rowh+3,w-left-right,rowh,fill=1,stroke=0)
            pdf.setFillColor(navy);pdf.setFont('Helvetica',7.2);pdf.drawString(left+5,y-7,str(service)[:44])
            if uf:pdf.setFont('Helvetica',6);pdf.drawRightString(left+labelw-6,y-7,str(uf)[:12])
            for i,(code,name) in enumerate(chunk):
                x=left+labelw+i*cw;q=quantities[(sid,code,name)]
                if q==0:pdf.setFillColor(red);pdf.rect(x,y-rowh+3,cw,rowh,fill=1,stroke=0)
                else:pdf.setFillColor(navy);pdf.setFont('Helvetica-Bold',font);pdf.drawCentredString(x+cw/2,y-7,str(q))
                pdf.setStrokeColor(border);pdf.line(x,y-rowh+3,x,y+3)
            pdf.setStrokeColor(border);pdf.line(left,y-rowh+3,w-right,y-rowh+3);y-=rowh
        y-=8;pdf.setFillColor(navy);pdf.setFont('Helvetica-Bold',8);pdf.drawString(left+5,y,'TOTAL PAR ARTICLE')
        for i,(code,name) in enumerate(chunk):
            total=sum(quantities[(sid,code,name)] for sid,_,_ in services)
            pdf.drawCentredString(left+labelw+(i+.5)*cw,y,str(total))
        pdf.setFont('Helvetica',7);pdf.setFillColor(colors.HexColor('#718096'));pdf.drawString(left,18,'Cases rose clair : aucune livraison enregistrée pour cet article et ce service sur la période.')
        pdf.showPage()
    pdf.save();out.seek(0)
    return send_file(out,mimetype='application/pdf',as_attachment=True,download_name='lingerie_livraisons_'+start+'_'+end+'.pdf')

@app.delete('/api/admin/services/<int:sid>')
@login_required
@admin_required
def delete_service(sid):
    # Archive rather than cascade delete: preserve all past movements and statistics.
    with db() as c:
        row=c.execute('SELECT name FROM services WHERE id=%s',(sid,)).fetchone()
        if not row:return jsonify(error='Service introuvable'),404
        c.execute('UPDATE services SET active=FALSE WHERE id=%s',(sid,));audit(c,'service_archive',row['name'])
    return {'ok':True}

# Initialisation au chargement du module : fonctionne avec Gunicorn/Render (contrairement à __main__).
init_db()

if __name__ == '__main__':
    app.run(host='0.0.0.0',port=int(os.getenv('PORT',5000)))
