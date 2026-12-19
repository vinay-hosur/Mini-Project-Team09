import csv


def detect_delimiter(source):
    sample = source.read(8192)
    source.seek(0)
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t").delimiter
    except csv.Error:
        return ","
