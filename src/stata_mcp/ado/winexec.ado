*! winexec for console sessions. Starts a program and does not wait for it.
program define winexec
    version 17
    if "`c(os)'" == "Windows" {
        shell start "" `0'
    }
    else {
        shell `0' >/dev/null 2>&1 &
    }
end
