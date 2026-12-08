package com.acme.shop.common;

import java.io.File;
import java.io.FileReader;
import java.io.IOException;
import java.nio.charset.StandardCharsets;

public class TextFiles {
    public String readFirstChars(File file) throws IOException {
        try (FileReader reader = new FileReader(file)) {
            char[] buf = new char[64];
            int n = reader.read(buf);
            return n > 0 ? new String(buf, 0, n) : "";
        }
    }

    public String decode(byte[] bytes) {
        return new String(bytes);
    }

    public byte[] encodeUtf8(String value) {
        return value.getBytes(StandardCharsets.UTF_8);
    }
}
