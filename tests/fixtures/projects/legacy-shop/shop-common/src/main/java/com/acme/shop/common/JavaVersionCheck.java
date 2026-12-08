package com.acme.shop.common;

public class JavaVersionCheck {
    public int majorFromSystemProperty() {
        String version = System.getProperty("java.version");
        return Integer.parseInt(version.substring(2, 3));
    }
}
