from PIL import Image
import sys
S='/private/tmp/claude-501/s/063511418000/scratchpad/'
def op(f):
    try: return Image.open(f).convert('RGB')
    except Exception: return None
W=Image.new('RGB',(1950,870))
for r,t in enumerate(('oa','or')):
    for k,i in enumerate({"oa":(29,30,31),"or":(32,33,34)}[t]):
        im=op('out/tmp/rouge/r_%s/logs/t_%d.png'%(t,i))
        if im: W.paste(im.crop((450,330,930,650)).resize((650,433)),(k*650,r*435))
W.save(S+'z3.png')
W=Image.new('RGB',(1960,910)); a=int(sys.argv[2])
for n,i in enumerate(range(a,a+24)):
    im=op('out/tmp/rouge/m_%s/logs/t_%d.png'%(sys.argv[1],i))
    if im: W.paste(im.resize((320,225)),(n%6*324,n//6*227))
W.save(S+'menu.png')
