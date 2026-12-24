dvbv5-scan -I channel -O zap -o channels-audrix.conf fr-Audrix
dvbv5-zap -a 0 -I zap -o test.ts -c ~/Documents/projets/python/recorder/transmitters/channels-audrix.conf -t 60 M6
