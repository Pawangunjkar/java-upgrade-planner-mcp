package com.acme.shop.common;

import org.junit.jupiter.api.Test;
import java.nio.charset.StandardCharsets;
import static org.junit.jupiter.api.Assertions.assertEquals;

class TextFilesTest {
    @Test
    void decodesUtf8() {
        TextFiles tf = new TextFiles();
        assertEquals("hello", tf.decode("hello".getBytes(StandardCharsets.UTF_8)));
    }
}
