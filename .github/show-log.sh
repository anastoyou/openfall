#!/bin/bash
# Show the end of run.log on the build's summary page, which can be read without signing
# in. GitHub cuts a message after 4096 characters, so a failed job gets several.
# Usage: show-log.sh success|failure
if [ "$1" = failure ]; then kind=error; size=28000; else kind=notice; size=3500; fi
touch run.log
export kind size
grep -vE '^[0-9]+ (INFO|WARNING): ' run.log | perl -0777 -ne '
    s/\r//g;
    $_ = substr($_, -$ENV{size}) if length > $ENV{size};
    while (/(.{1,3500})(?:\n|\z)/gs) {
        my $part = $1;
        $part =~ s/%/%25/g;
        $part =~ s/\n/%0A/g;
        printf "::%s title=Log, part %d::%s\n", $ENV{kind}, ++$number, $part;
    }'
