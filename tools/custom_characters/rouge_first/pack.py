"""addon_slot.zip without the replaced files' old bytes -> addon_phone.zip (each entry's stored bytes copied as they are)."""
import zipfile,struct,sys,zlib
from concurrent.futures import ThreadPoolExecutor
A='out/tmp/rouge/addon_slot.zip'; B='out/tmp/rouge/addon_phone.zip'
z=zipfile.ZipFile(A); f=open(A,'rb'); o=zipfile.ZipFile(B,'w',allowZip64=True)
for i in sorted(z.infolist(),key=lambda i:i.header_offset):
    f.seek(i.header_offset); h=f.read(30); assert h[:4]==b'PK\3\4'; n,x=struct.unpack_from('<HH',h,26); left=30+n+x+i.compress_size; assert not i.flag_bits&8,i.filename
    f.seek(i.header_offset); i.header_offset=o.fp.tell()
    while left: b=f.read(min(left,1<<24)); assert b; o.fp.write(b); left-=len(b)
    o.filelist.append(i); o.NameToInfo[i.filename]=i
o.start_dir=o.fp.tell(); o._didModify=True; o.close()
a,b=zipfile.ZipFile(A),zipfile.ZipFile(B); assert a.namelist() and sorted(a.namelist())==sorted(b.namelist())
def chk(part):
    q=zipfile.ZipFile(B); n=0
    for name in part:
        with q.open(name) as s:
            while s.read(1<<22): pass      # the reader checks each file's CRC at its end
        n+=1
    return n
L=sorted(b.namelist(),key=lambda n:-b.getinfo(n).file_size)
with ThreadPoolExecutor(4) as e: print('files read back with a good checksum:',sum(e.map(chk,[L[k::4] for k in range(4)])),'of',len(L))
assert all(a.getinfo(n).CRC==b.getinfo(n).CRC for n in L)
