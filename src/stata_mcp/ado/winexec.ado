*! winexec for console sessions. Starts a program and does not wait for it.
program define winexec
    version 17
    if "`c(os)'" == "Windows" {
        * shell would wait for the program, even with start. See launch in engine.py.
        python: __import__("stata_mcp.engine").engine.launch()
        if `"`problem'"' != "" {
            display as error `"could not start `0'"'
            display as error `"`problem'"'
            exit 601
        }
    }
    else {
        shell `0' >/dev/null 2>&1 &
    }
end
