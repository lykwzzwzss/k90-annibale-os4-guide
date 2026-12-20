#!/usr/bin/env python3
import importlib.util, hashlib, os, sys
from importlib.machinery import SourceFileLoader
AVB = os.environ.get('AVBTOOL', '/path/to/k90kernel/rom/tools/bin/avbtool')
LINE=sys.argv[1]
NEW=sys.argv[2]
spec=importlib.util.spec_from_loader('avb', SourceFileLoader('avb', AVB))
avb=importlib.util.module_from_spec(spec); spec.loader.exec_module(avb)
t=avb.Avb()
def load(p):
    f,h,d,_=t._parse_image(avb.ImageHandler(p, read_only=True))
    return h,d
h1,d1=load(LINE); h2,d2=load(NEW)
fields=['magic','required_libavb_version_major','required_libavb_version_minor','authentication_data_block_size','auxiliary_data_block_size','algorithm_type','hash_offset','hash_size','signature_offset','signature_size','public_key_offset','public_key_size','public_key_metadata_offset','public_key_metadata_size','descriptors_offset','descriptors_size','rollback_index','flags','rollback_index_location','release_string']
print('header_field_differences:', [x for x in fields if getattr(h1,x)!=getattr(h2,x)])
print('descriptor_count old/new:', len(d1), len(d2))
for i,(a,b) in enumerate(zip(d1,d2)):
    if a.encode()!=b.encode():
        name=getattr(a,'partition_name',None)
        print('descriptor_changed index',i,'type',type(a).__name__,'partition',name)
        if isinstance(a, avb.AvbChainPartitionDescriptor):
            print('  old pubkey sha1', hashlib.sha1(a.public_key).hexdigest())
            print('  new pubkey sha1', hashlib.sha1(b.public_key).hexdigest())
        if isinstance(a, avb.AvbHashtreeDescriptor):
            for f in ['image_size','tree_offset','tree_size','fec_num_roots','fec_offset','fec_size','salt','root_digest']:
                va=getattr(a,f); vb=getattr(b,f)
                if va!=vb: print('  ',f, va if isinstance(va,int) else va.hex(), '->', vb if isinstance(vb,int) else vb.hex())
print('unchanged_descriptors_identical:', sum(1 for a,b in zip(d1,d2) if a.encode()==b.encode()), 'of', len(d1))
