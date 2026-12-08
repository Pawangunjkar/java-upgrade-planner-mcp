package com.acme.shop.common;

import javax.annotation.Nonnull;
import javax.sql.DataSource;
import javax.xml.bind.annotation.XmlElement;
import javax.xml.bind.annotation.XmlRootElement;

@XmlRootElement(name = "legacyDto")
public class LegacyDto {

    private String id;
    private DataSource dataSource;

    @XmlElement
    @Nonnull
    public String getId() {
        return id == null ? "" : id;
    }

    public void setId(@Nonnull String id) {
        this.id = id;
    }

    public DataSource getDataSource() {
        return dataSource;
    }
}
