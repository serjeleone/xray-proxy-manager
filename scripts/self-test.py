"""Optional on-device test. Uses isolated temporary data and loopback ports.
Does not change the installed service, subscription, or macOS proxy settings.
Run using the bundled Python after installation.
"""
import contextlib, http.server, json, os, pathlib, signal, socket, socketserver, struct, subprocess, sys, tempfile, threading, time, urllib.request
RUNTIME=pathlib.Path(os.environ.get('XPM_RUNTIME_DIR', '/Library/Application Support/XrayProxyManager/runtime'))
XRAY=RUNTIME/'bin/xray'
SB=RUNTIME/'bin/sing-box'
APP=RUNTIME/'app'

def port():
 with socket.socket() as s:s.bind(('127.0.0.1',0));return s.getsockname()[1]
def wait(fn,timeout=15):
 until=time.monotonic()+timeout;last=None
 while time.monotonic()<until:
  try:
   result=fn()
   if result:return result
  except Exception as e:last=e
  time.sleep(.15)
 raise AssertionError(f'Timed out: {last}')
def receive(sock,n):
 result=b''
 while len(result)<n:
  chunk=sock.recv(n-len(result))
  if not chunk:raise EOFError('connection closed')
  result+=chunk
 return result
class Echo(socketserver.BaseRequestHandler):
 def handle(self):
  while data:=self.request.recv(4096):self.request.sendall(data)
class UdpEcho(socketserver.BaseRequestHandler):
 def handle(self):
  data,sock=self.request;sock.sendto(data,self.client_address)
class TCP(socketserver.ThreadingTCPServer):daemon_threads=True;allow_reuse_address=True
class UDP(socketserver.ThreadingUDPServer):daemon_threads=True;allow_reuse_address=True

def main():
 processes=[];servers=[];manager=None;stream=None;udp_control=None
 temp=pathlib.Path(tempfile.mkdtemp(prefix='xpm-integration-'));print('Test data:',temp,flush=True)
 ui,proxy,api,slotA,slotB,backA,backB=[port() for _ in range(7)]
 subscription=[{'remarks':f'Test {name}','outbounds':[{'tag':f'proxy-{name.lower()}','protocol':'socks','settings':{'servers':[{'address':'127.0.0.1','port':p}]}}]} for name,p in [('A',backA),('B',backB)]]
 class HTTP(http.server.BaseHTTPRequestHandler):
  def log_message(self,*_):pass
  def do_GET(self):
   body=json.dumps(subscription).encode() if self.path=='/subscription' else b'ok'
   self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
 for server in [TCP(('127.0.0.1',0),Echo),UDP(('127.0.0.1',0),UdpEcho),http.server.ThreadingHTTPServer(('127.0.0.1',0),HTTP)]:
  servers.append(server);threading.Thread(target=server.serve_forever,daemon=True).start()
 echo,udpecho,http_server=servers;httpport=http_server.server_address[1]
 base=f'http://127.0.0.1:{ui}'
 opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
 def request(path,body=None,headers=None):
  req=urllib.request.Request(base+path,data=None if body is None else json.dumps(body).encode(),headers={'Content-Type':'application/json',**(headers or {})})
  with opener.open(req,timeout=10) as r:return json.load(r)
 def status():return request('/api/status')
 def socks(command=1,target=None):
  s=socket.create_connection(('127.0.0.1',proxy),timeout=5);s.sendall(b'\x05\x01\x00');assert receive(s,2)==b'\x05\x00'
  host,p=target or ('0.0.0.0',0)
  s.sendall(bytes([5,command,0,1])+socket.inet_aton(host)+struct.pack('!H',p))
  head=receive(s,4);assert head[:2]==b'\x05\x00',head
  addr=socket.inet_ntoa(receive(s,4)) if head[3]==1 else None
  assert addr is not None
  response_port=struct.unpack('!H',receive(s,2))[0]
  return s,(addr,response_port)
 def start():
  env={**os.environ,'XPM_DATA_DIR':str(temp),'XPM_XRAY_BIN':str(XRAY),'XPM_SING_BOX_BIN':str(SB),'PYTHONDONTWRITEBYTECODE':'1','PYTHONUNBUFFERED':'1'}
  return subprocess.Popen([sys.executable,str(APP/'manager.py')],env=env,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
 try:
  for p in (backA,backB):
   conf=temp/f'backend-{p}.json';conf.write_text(json.dumps({'log':{'loglevel':'warning'},'inbounds':[{'listen':'127.0.0.1','port':p,'protocol':'socks','settings':{'udp':True}}],'outbounds':[{'protocol':'freedom'}]}))
   proc=subprocess.Popen([str(XRAY),'-config',str(conf)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);processes.append(proc)
  options={'subscription_url':'','proxy_listen_address':'127.0.0.1','proxy_allowed_cidrs':['127.0.0.0/8'], 'proxy_port':proxy,'ui_port':ui,'gateway_api_port':api,'socks_tcp_a':slotA,'socks_tcp_b':slotB,'auto_checker_enabled':False,'auto_switch_best_enabled':False,'auto_switch_excluded':'','drain_quiet_seconds':5,'drain_poll_interval_seconds':1,'primary_test_url':f'http://127.0.0.1:{httpport}/ok','secondary_test_url':f'http://127.0.0.1:{httpport}/secondary','auto_check_interval_seconds':10}
  (temp/'options.json').write_text(json.dumps(options));log=open(temp/'process.log','w')
  manager=start();wait(status)
  assert not status()['xray_running']; print('PASS first-run UI without subscription',flush=True)
  try:request('/api/status',headers={'Host':'attacker.invalid'})
  except urllib.error.HTTPError as e:assert e.code==403
  else:raise AssertionError('invalid Host accepted')
  try:request('/api/settings',{},headers={'Origin':'http://attacker.invalid'})
  except urllib.error.HTTPError as e:assert e.code==403
  else:raise AssertionError('cross-origin write accepted')
  try:request('/api/traffic',{'enabled':True})
  except urllib.error.HTTPError as e:assert e.code==404
  else:raise AssertionError('retired router endpoint exists')
  print('PASS web request boundaries and removed traffic control',flush=True)
  wait(lambda:not status()['jobs']['refresh'].get('startup'),25)
  request('/api/settings',{'changes':{'subscription_url':f'http://127.0.0.1:{httpport}/subscription'}})
  request('/api/refresh',{})
  wait(lambda:status()['xray_running'],25)
  wait(lambda:not status()['jobs']['latency']['running'])
  wait(lambda:status()['proxy']['connections_available'])
  assert status()['proxy']['established_connections']==0
  print('PASS subscription activation and idle Pause status',flush=True)
  stream,_=socks(target=echo.server_address);stream.sendall(b'before-switch');assert receive(stream,13)==b'before-switch'
  wait(lambda:status()['proxy']['established_connections']>=1)
  print('PASS SOCKS5 and active Play status',flush=True)
  curl=subprocess.run(['/usr/bin/curl','--noproxy','','-fsS','--max-time','5','-x',f'http://127.0.0.1:{proxy}',f'http://127.0.0.1:{httpport}/ok'],capture_output=True,text=True);assert curl.returncode==0,curl.stderr;assert curl.stdout=='ok'
  print('PASS HTTP proxy on the same port',flush=True)
  udp_control,relay=socks(3)
  if relay[0]=='0.0.0.0':relay=('127.0.0.1',relay[1])
  with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as u:
   u.settimeout(5);body=b'udp-through-xray';packet=b'\0\0\0\x01'+socket.inet_aton('127.0.0.1')+struct.pack('!H',udpecho.server_address[1])+body;u.sendto(packet,relay);result,_=u.recvfrom(4096);assert result.endswith(body),result
  udp_control.close();udp_control=None
  print('PASS SOCKS5 UDP relay through Xray',flush=True)
  before=status();old=before['blue_green']['active_slot'];old_id=before['active']['id'];other=next(c['id'] for c in before['candidates'] if c['id']!=old_id)
  request('/api/select',{'id':other});wait(lambda:status()['active']['id']==other,25)
  time.sleep(7)
  assert status()['blue_green']['slots'][old]['running'];assert status()['blue_green']['slots'][old]['draining']
  stream.sendall(b'after-switch');assert receive(stream,12)==b'after-switch';stream.close();stream=None
  # Closing the UDP control socket may leave an idle UDP tracker until timeout;
  # close test UDP flows explicitly through the local authenticated API.
  cfg=json.loads((temp/'sing-box.json').read_text());secret=cfg['experimental']['clash_api']['secret']
  api_opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
  def local_api(path,method='GET'):
   req=urllib.request.Request(f'http://127.0.0.1:{api}'+path,headers={'Authorization':'Bearer '+secret},method=method)
   with api_opener.open(req,timeout=3) as r:return r.read()
  for c in json.loads(local_api('/connections'))['connections']:
   if c.get('metadata',{}).get('network')=='udp':local_api('/connections/'+c['id'],'DELETE')
  wait(lambda:not status()['blue_green']['slots'][old]['running'],20)
  wait(lambda:status()['proxy']['established_connections']==0)
  print('PASS smooth A/B switch preserves established TCP, then drains old slot',flush=True)
  request('/api/settings',{'changes':{'auto_checker_enabled':True,'ui_max_ping_ms':777}})
  wait(lambda:status()['auto_checker']['last_check_at'] is not None,20)
  assert not status()['auto_checker']['last_error']
  print('PASS background active-slot health checker',flush=True)
  # Kill only the owned sing-box process; the manager must recreate it.
  gateway_pid=status()['proxy']['gateway_pid']
  os.kill(gateway_pid,signal.SIGKILL)
  wait(lambda:status()['proxy']['gateway_running'] and status()['proxy']['gateway_pid'] != gateway_pid and status()['selector']['available'],15)
  s,_=socks(target=echo.server_address);s.sendall(b'recovered');assert receive(s,9)==b'recovered';s.close()
  print('PASS local gateway crash recovery',flush=True)
  # Single-slot mode still routes through the same public endpoint.
  request('/api/mode',{'dual_slot_enabled':False});wait(lambda:status()['blue_green']['mode']=='single')
  s,_=socks(target=echo.server_address);s.sendall(b'single');assert receive(s,6)==b'single';s.close()
  request('/api/mode',{'dual_slot_enabled':True})
  print('PASS single/dual mode transitions',flush=True)
  manager.terminate();assert manager.wait(timeout=20)==0;manager=None
  # Restart without subscription server to exercise the persisted last-good path.
  http_server.shutdown();http_server.server_close();servers.remove(http_server)
  manager=start();wait(status)
  wait(lambda:status()['xray_running'],55)
  assert status()['ui_settings']['max_ping_ms']==777
  s,_=socks(target=echo.server_address);s.sendall(b'cached');assert receive(s,6)==b'cached';s.close()
  print('PASS persisted settings and cached-subscription offline restart',flush=True)
  # The installed GUI helper writes into the installed data directory; this
  # isolated test supplies its own SSID snapshots and does not need Location.
  def wifi_sample(name):
   target=temp/'wifi-status.json';staged=temp/'wifi-status.test.tmp'
   staged.write_text(json.dumps({'enabled':True,'available':True,'ssids':[name],'updated_at':time.time()}));staged.replace(target)
  def proxy_open():
   with socket.socket() as probe:
    probe.settimeout(1);return probe.connect_ex(('127.0.0.1',proxy))==0
  wifi_sample('XPM self-test Home')
  request('/api/settings',{'changes':{'wifi_pause_enabled':True,'wifi_pause_ssids':['XPM self-test Home']}})
  wait(lambda:status()['wifi']['paused'] and not proxy_open())
  assert status()['wifi']['reason']=='excluded_network'
  wifi_sample('XPM self-test Cafe')
  wait(lambda:not status()['wifi']['paused'] and proxy_open())
  s,_=socks(target=echo.server_address);s.sendall(b'wifi-resumed');assert receive(s,12)==b'wifi-resumed';s.close()
  request('/api/settings',{'changes':{'wifi_pause_enabled':False}})
  print('PASS Wi-Fi policy closes proxy port, keeps UI available, and restores traffic on exit (simulated SSIDs)',flush=True)
  manager.terminate();assert manager.wait(timeout=20)==0;manager=None
  for p in (proxy,api,slotA,slotB,ui):
   with socket.socket() as s:assert s.connect_ex(('127.0.0.1',p))!=0,p
  print('PASS graceful shutdown releases all service ports',flush=True)
  print('ALL END-TO-END CHECKS PASSED',flush=True)
 finally:
  if stream:stream.close()
  if udp_control:udp_control.close()
  if manager:
   manager.terminate()
   try:manager.wait(timeout=15)
   except subprocess.TimeoutExpired:os.killpg(manager.pid,signal.SIGKILL);manager.wait()
  for p in processes:
   p.terminate()
   try:p.wait(timeout=5)
   except subprocess.TimeoutExpired:p.kill();p.wait()
  for s in servers:s.shutdown();s.server_close()
if __name__=='__main__':main()
