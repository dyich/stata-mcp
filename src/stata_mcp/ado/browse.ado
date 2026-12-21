*! browse for sessions without a data window. Shows the first rows instead.
program define browse
    version 17
    syntax [varlist(default=none)] [if] [in] [, *]
    if c(N) == 0 | c(k) == 0 {
        display as text "(no data in memory)"
        exit
    }
    * The real command leaves r() alone.
    tempname results
    _return hold `results'
    marksample touse, novarlist
    tempvar row
    quietly generate long `row' = sum(`touse')
    display as text "(no data window here, " `row'[_N] " rows selected, first 10 shown)"
    if "`varlist'" == "" {
        unab varlist : _all
        local varlist : list varlist - touse
        local varlist : list varlist - row
    }
    list `varlist' if `touse' & `row' <= 10, abbreviate(16)
    _return restore `results'
end
