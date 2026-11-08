#!/usr/bin/env python3
"""Generate an advertisement for the NAS host's existing Bonjour/Avahi service.
Does not install a daemon, change host files, or advertise a Docker bridge address.
"""
import argparse
import xml.etree.ElementTree as ET

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--name', default='PrimeTime')
parser.add_argument('--port', type=int, default=8090)
parser.add_argument('--host', help='Optional reachable LAN hostname (otherwise use advertising host)')
args = parser.parse_args()
if not args.name.strip() or len(args.name.encode('utf-8')) > 63 or any(ord(c) < 32 for c in args.name):
    parser.error('name must be a nonempty service name of at most 63 UTF-8 bytes')
if not 1 <= args.port <= 65535:
    parser.error('port must be between 1 and 65535')
if args.host and (any(c.isspace() for c in args.host) or any(c in args.host for c in '/:@')):
    parser.error('host must be a LAN hostname, without scheme, port, or credentials')
root = ET.Element('service-group')
ET.SubElement(root, 'name').text = args.name
service = ET.SubElement(root, 'service')
ET.SubElement(service, 'type').text = '_primetime._tcp'
if args.host:
    ET.SubElement(service, 'host-name').text = args.host
ET.SubElement(service, 'port').text = str(args.port)
ET.SubElement(service, 'txt-record').text = 'version=1'
ET.SubElement(service, 'txt-record').text = 'path=/'
ET.indent(root)
print('<?xml version="1.0" standalone="no"?>')
print('<!DOCTYPE service-group SYSTEM "avahi-service.dtd">')
print(ET.tostring(root, encoding='unicode'))
