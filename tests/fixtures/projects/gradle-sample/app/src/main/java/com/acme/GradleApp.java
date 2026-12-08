package com.acme;

import javax.servlet.http.HttpServletRequest;

public class GradleApp {
    public String path(HttpServletRequest req) {
        return req.getRequestURI();
    }
}
