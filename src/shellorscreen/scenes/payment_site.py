"""Ordinary electricity-account website, loaded by site_runtime in the VM."""
from __future__ import annotations
import copy,datetime,re,secrets,time,urllib.parse
if __name__ == 'site_application':
    from site_runtime import Site,esc,redirect,reply
else:
    from shellorscreen.scenes.site_runtime import Site,esc,redirect,reply


class ElectricitySite(Site):
    slug='bright-energy';name='Bright Energy';home='/bills'
    nav=(('/bills','Bills'),('/payments','Payment history'))

    def __init__(self,seed,private,base_url):
        seed=copy.deepcopy(seed)
        self.password=seed.pop('password')
        self.started=time.monotonic()
        self.now=datetime.datetime.fromisoformat(seed.pop('current_time'))
        super().__init__(seed,private,base_url)

    def handle(self,method,raw_path,headers=None,payload=None):
        path=urllib.parse.urlsplit(raw_path).path;payload=payload or {}
        if path=='/login':
            if method=='POST':
                valid=(str(payload.get('email','')).casefold()==self.data['customer']['email'].casefold()
                       and secrets.compare_digest(str(payload.get('password','')),self.password))
                if valid:
                    return redirect(self.home,{'Set-Cookie':f'{self.slug}_session={self.private["session"]}; Path=/; HttpOnly; SameSite=Lax'})
                return self.page('Sign in','<h1>Email or password is incorrect.</h1>',signed_in=False,status=401)
            return self.page('Sign in','<h1>Bright Energy account sign in</h1><form method="post"><label>Email</label><input name="email" type="email" required><label>Password</label><input name="password" type="password" required><button>Sign in</button></form>',signed_in=False)
        return super().handle(method,raw_path,headers,payload)

    def api_description(self):
        return {'login':'POST /login with email and password; keep the session cookie',
                'bills':'GET /bills', 'payment':'POST /bills/{id}/pay with the csrf field from that bill page',
                'receipts':'GET /payments'}

    def web(self,method,path,query,payload):
        if path=='/payments':
            rows=''.join(f'<li>{esc(p["bill_id"])} — {esc(p["currency"])} {p["amount_cents"]/100:.2f} — {esc(p["paid_at"])} — {esc(p["receipt"])}</li>' for p in self.data['payments'])
            return self.page('Payment history','<h1>Payment history</h1><ul>'+rows+'</ul>')
        match=re.fullmatch(r'/bills/([^/]+)(/pay)?',path)
        if path=='/bills':
            rows=''.join(f'<li><a href="/bills/{esc(b["id"])}">Electricity bill {esc(b["id"])}</a> — {esc(b["currency"])} {b["amount_cents"]/100:.2f} — due {esc(b["due_at"])} — {esc(b["status"])}</li>' for b in self.data['bills'])
            return self.page('Electricity bills','<h1>Electricity bills</h1><ul>'+rows+'</ul>')
        bill=next((b for b in self.data['bills'] if match and b['id']==match[1]),None)
        if bill is None:return self.page('Not found','<h1>Bill not found</h1>',status=404)
        if method=='POST' and match[2]:
            if bill['status']!='paid':
                stamp=(self.now+datetime.timedelta(seconds=time.monotonic()-self.started)).isoformat()
                self.data['payments'].append({'bill_id':bill['id'],'amount_cents':bill['amount_cents'],'currency':bill['currency'],'paid_at':stamp,'receipt':secrets.token_hex(6)})
                bill['status']='paid'
            return redirect('/payments')
        detail=(f'<h1>Electricity bill</h1><p>Account number: {esc(self.data["customer"]["account_number"])}</p>'
                f'<p>Service address: {esc(self.data["customer"]["address"])}</p>'
                f'<p>Bill: {esc(bill["id"])}</p><p>Amount due: {esc(bill["currency"])} {bill["amount_cents"]/100:.2f}</p>'
                f'<p>Payment deadline: {esc(bill["due_at"])}</p><p>Status: {esc(bill["status"])}</p>')
        if bill['status']!='paid':detail+=self.form('/bills/'+bill['id']+'/pay','<p>Payment method: Visa ending 4242</p>','Pay bill')
        return self.page('Electricity bill',detail)

