package com.acme.shop.common;

import java.util.ArrayList;

public class CustomItemList extends ArrayList<String> {
    public Object getFirst() {
        return isEmpty() ? null : get(0);
    }
}
