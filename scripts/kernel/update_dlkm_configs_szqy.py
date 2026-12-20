#!/usr/bin/env python3
import argparse, os, stat

def esc(p):
    special = set('.+()[]{}*?|^$')
    return ''.join(('\\' + c) if c in special else c for c in p)

ap = argparse.ArgumentParser()
ap.add_argument('--stock-fs-config', required=True)
ap.add_argument('--stock-file-contexts', required=True)
ap.add_argument('--root', required=True)
ap.add_argument('--old-version', required=True)
ap.add_argument('--new-version', required=True)
ap.add_argument('--out-fs-config', required=True)
ap.add_argument('--out-file-contexts', required=True)
args = ap.parse_args()

with open(args.stock_fs_config) as f:
    fs_text = f.read()
with open(args.stock_file_contexts) as f:
    fc_text = f.read()

fs_text = fs_text.replace(args.old_version, args.new_version)
fc_text = fc_text.replace(esc(args.old_version), esc(args.new_version))

root_paths = set()
for dp, dns, fns in os.walk(args.root):
    for d in dns:
        root_paths.add('/' + os.path.relpath(os.path.join(dp, d), args.root))
    for f in fns:
        root_paths.add('/' + os.path.relpath(os.path.join(dp, f), args.root))
root_esc = {esc(p) for p in root_paths}

def keep_fs(line):
    if not line.strip():
        return True
    p = line.split()[0]
    if (p.startswith('/lib/modules/') or p.startswith('/flatten/')) and p not in root_paths:
        return False
    return True

def keep_fc(line):
    if not line.strip():
        return True
    p = line.split()[0]
    if (p.startswith('/lib/modules/') or p.startswith('/flatten/')) and p not in root_esc:
        return False
    return True

fs_lines = fs_text.splitlines()
fc_lines = fc_text.splitlines()
removed_fs = sum(1 for l in fs_lines if not keep_fs(l))
removed_fc = sum(1 for l in fc_lines if not keep_fc(l))
fs_lines = [l for l in fs_lines if keep_fs(l)]
fc_lines = [l for l in fc_lines if keep_fc(l)]
fs_text = '\n'.join(fs_lines) + '\n'
fc_text = '\n'.join(fc_lines) + '\n'

fs_paths = set()
for line in fs_lines:
    if line.strip():
        fs_paths.add(line.split()[0])
fc_paths = set()
for line in fc_lines:
    if line.strip():
        fc_paths.add(line.split()[0])

new_fs = []
new_fc = []
for p in sorted(root_paths):
    if p not in fs_paths:
        st = os.lstat(args.root + p)
        mode = '0755' if stat.S_ISDIR(st.st_mode) else '0644'
        new_fs.append('{} 0 0 {}'.format(p, mode))
        fs_paths.add(p)
    ep = esc(p)
    if ep not in fc_paths:
        new_fc.append('{} u:object_r:system_dlkm_file:s0'.format(ep))
        fc_paths.add(ep)

if new_fs:
    fs_text = fs_text.rstrip('\n') + '\n' + '\n'.join(new_fs) + '\n'
if new_fc:
    fc_text = fc_text.rstrip('\n') + '\n' + '\n'.join(new_fc) + '\n'
with open(args.out_fs_config, 'w') as f:
    f.write(fs_text)
with open(args.out_file_contexts, 'w') as f:
    f.write(fc_text)
print('removed_fs_entries', removed_fs)
print('removed_fc_entries', removed_fc)
print('added_fs_entries', len(new_fs))
print('added_fc_entries', len(new_fc))
for x in new_fs: print('FS+ ' + x)
for x in new_fc: print('FC+ ' + x)
