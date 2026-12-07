from pathlib import Path
import re,json,hashlib,math
d=Path('tmp/episode4')
p=next(Path('D:/下载').glob('台湾2-第4期*spoken.srt'))
t=next(Path('C:/Users/Administrator/Desktop/视频生产').glob('TubeAiFolw_SRT*.xlsx'))
def ms(s):
 h,m,s,f=map(int,re.split('[:,]',s));return ((h*60+m)*60+s)*1000+f
c=[]
for b in re.split(r'\n\s*\n',p.read_text('utf-8-sig').strip()):
 label,times,body=b.split('\n',2); a,z=times.split(' --> '); n=len(c)+1;c.append([f'C{n:06}',n,label,ms(a),ms(z),body])
beats=[line.split('|') for line in (d/'beats.txt').read_text('utf-8-sig').splitlines()]
refs={'花瓶':'透明直身玻璃瓶、浅木餐桌、画面左侧窗光。仅作容器与空间参考，花的生长阶段由本镜决定。','心经':'米白软封经本，浅木书桌，深青布书签。书页避免可辨伪字，经句另排。','中论':'靛蓝布封论书，米色薄纸，细灰纸签。与米白经本易于分辨。','太太':'虚构台湾年长女性，灰白短发、灰蓝棉衫；自然皮肤与姿态，普通家庭窗边柔光。','茶杯':'白釉直壁瓷杯，小弧形把手，无花纹，杯内污洁状态按镜头确定。','数花':'透明宽口矮瓶，浅木台面，无装饰，浅粉色切枝各自分开，数量完全服从本镜。'}
assets=[];links=[];shots=[];sc=[]
for i,(k,v) in enumerate(refs.items(),1):assets.append([f'A{i:06}',f'E{i:06}','character' if k=='太太' else 'prop',k,'主版','generate',v,None])
for j,(start,key,img,mov) in enumerate(beats):
 a=int(start); b=int(beats[j+1][0]) if j+1<len(beats) else len(c)
 end=c[b][3] if b<len(c) else c[-1][4]
 cnt=min(b-a,max(1,round((end-c[a][3])/10500)))
 cuts=[a]
 for h in range(1,cnt):
  target=c[a][3]+(end-c[a][3])*h/cnt
  cuts.append(min(range(cuts[-1]+1,b-(cnt-h-1)),key=lambda x:abs(c[x][3]-target)))
 cuts.append(b)
 for h,(lo,hi) in enumerate(zip(cuts,cuts[1:])):
  n=len(shots)+1;sid=f'S{n:06}';beg=c[lo][3];fin=c[hi][3] if hi<len(c) else end
  role='平视中景，交代人物或物件与周围空间' if h==0 and cnt>1 else ('侧上方近景，保留关键接触位置' if h%2 else '低对比细节近景，将焦点留在观察对象')
  action=mov if h==cnt-1 else ('机位稳定，让观众先看清主体所在的位置和相邻物件的距离。主体维持起始状态。' if h==0 else '缓慢收窄取景，显出原有的表面细节；维持动作开始前的相对位置。')
  # Each shot receives its own narration context; never render this text into the image.
  quote=''.join(x[5] for x in c[lo:hi])
  k={'花开':'花瓶','落瓣':'花瓶','陪伴':'太太','夫妻':'太太'}.get(key,key)
  note='本镜口播：'+quote
  if key in ['心经','中论']:note+='。引文如需上屏，由剪辑按本镜口播核对原典、后期排繁体字。'
  if key in ['太太','夫妻','陪伴']:note+='。生活情境示意。'
  shots.append([sid,n,beg,fin,fin-beg,'generate_image',role+'。'+img+'。'+action,'16:9，台湾生活纪实摄影。'+role+'。'+img+'。单一地点，保留自然材质和主体周围空间。','伪文字、水印、夸张光效',action+' 保持起始画面的主体身份、布景和光向，连续拍摄。',None,note])
  sc.extend([[sid,x[0]] for x in c[lo:hi]])
  if k in refs:links.append([sid,assets[list(refs).index(k)][0],1,refs[k]])
o=Path('outputs/台湾2第4期_心经不生不灭_分镜生产_v1.xlsx').resolve()
json.dump([str(t),str(o),[p.name.split('.spoken')[0],'srt_file',p.name,hashlib.sha256(p.read_bytes()).hexdigest(),'16:9','台湾家庭生活纪实摄影，克制的窗光、保留纸张与皮肤纹理，平视与器物细节结合，留足观察时间。','神像装饰、神迹、煽情哭戏、伪文字、水印'],c,shots,sc,assets,links],open(d/'data.json','w',encoding='utf8'),ensure_ascii=False)
