package com.acme.shop.common;

import sun.misc.BASE64Encoder;

public class Base64Codec {
    public String encode(byte[] data) {
        return new BASE64Encoder().encode(data);
    }
}
