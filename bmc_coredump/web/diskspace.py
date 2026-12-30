"""Local BMC filesystem counters in KiB. Never run an unqualified df."""
import re
import collector

# Use the same two CPU readings as parse_probe, without extending the sample.
GUARD = r"""
awk -v before="$first" -v after="$last" -v memory="$mem" 'BEGIN {
  if(split(memory,m," ")!=2 || m[1]!~/^[0-9]+$/ || m[2]!~/^[0-9]+$/ ||
     m[2]+0>m[1]+0 || m[2]+0<@FREE@ || m[2]+0<m[1]*@RATIO@) exit 1
  n=split(before,a," ")
  if(n<5 || split(after,b," ")!=n || a[1]!="cpu" || b[1]!="cpu") exit 1
  for(i=2;i<=n && i<=9;i++){
    if(a[i]!~/^[0-9]+$/ || b[i]!~/^[0-9]+$/ || b[i]-a[i]<0) exit 1
    sum+=b[i]-a[i]
    if(i==5 || i==6) idle+=b[i]-a[i]
  }
  if(sum<=0 || idle*100<=@IDLE@*sum) exit 1
}' || { printf 'BMC:diskSkip=pressure\n'; exit 0; }
"""

GUARD=GUARD.replace('@FREE@',str(collector.MIN_FREE)).replace('@RATIO@',str(collector.MIN_RATIO)).replace('@IDLE@',str(100-collector.CPU_LIMIT))

# mountinfo has optional fields before the separator. Only accept local
# filesystem roots, avoiding remote filesystems, subpath binds and overmounts.
QUERY = r"""
(
set -f
set -- $(awk '
 NR>512 {exit}
 {
   p=$5
   if (++seen[p]!=1 || $4!="/" || length(p)>96 || p!~/^\/[A-Za-z0-9_.\/-]*$/) next
   for(i=7;i<=NF && $i!="-";i++) {}
   f=$(i+1)
   if(f!~/^(tmpfs|devtmpfs|squashfs|cramfs|jffs2|ubifs|ext[234]|vfat|f2fs|erofs|overlay|rootfs|xfs|ramfs)$/) next
   if(p~/^\/(sys|proc)(\/|$)/ || $(i+2)!~/^[a-zA-Z0-9_.:\/-]+$/ || length($(i+2))>96) next
   paths[++n]=p
   meta[p]=p " " f " " ($6~/^ro(,|$)/?"ro":"rw") " " $(i+2)
 }
 END {
   if(NR>512)exit
   for(j=1;j<=n && j<=24;j++)if(seen[paths[j]]==1) print meta[paths[j]]
 }' /proc/self/mountinfo 2>/dev/null)
n=$#
while [ "$n" -ge 4 ]; do
 printf 'BMC:mount=%s %s %s %s\n' "$1" "$2" "$3" "$4"
 p=$1
 shift 4
 set -- "$@" "$p"
 n=$((n-4))
done
if [ "$#" -gt 0 ]; then
 df -k "$@" 2>/dev/null | awk 'NF>=5 && $(NF-1)~/^[0-9]+%$/ && NR<=50 {
   print "BMC:space=" $NF, $(NF-4), $(NF-3), $(NF-2), $(NF-1)
 }'
fi
)
:
"""


def parse(lines):
    mounts, rows = {}, {}
    for line in lines:
        if line.startswith('BMC:mount=') and len(mounts)<24:
            parts = line[10:].split()
            if len(parts)!=4:
                continue
            path, fs, mode, source = parts
            if (re.fullmatch(r'/[A-Za-z0-9_./-]{0,95}',path)
                    and re.fullmatch(r'[a-z0-9]+',fs) and mode in ('ro','rw')):
                mounts[path] = dict(path=path,fs=fs,ro=mode=='ro',source=source[:96])
        elif line.startswith('BMC:space='):
            parts = line[10:].split()
            if (len(parts)!=5 or parts[0] not in mounts or not re.fullmatch(r'[0-9]{1,3}%',parts[4])
                    or not all(re.fullmatch('[0-9]{1,15}',v) for v in parts[1:4])):
                continue
            total, used, free = map(int,parts[1:4])
            percent = int(parts[4][:-1])
            if total and used+free<=total and percent<=100:
                rows[parts[0]] = dict(mounts[parts[0]],total=total,used=used,free=free,percent=percent)
    return sorted(rows.values(),key=lambda row:row['path'])
