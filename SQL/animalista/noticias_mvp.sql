-- El Viajero Animalista — tabla de noticias de la primera fase (Cataluña).
--
-- Versión mínima para publicar lo que recoge scripts/animalista/crawl_noticias.py:
-- una fila por noticia con unas pocas columnas para ordenar y filtrar, y la
-- ficha completa en JSON. El esquema grande de schema.sql (CONTENIDOS y sus
-- tablas) sigue siendo el diseño de destino y no se aplica en esta fase.
--
-- Idempotente. Vive en animalista_db, dentro del mismo MySQL que events_db, y
-- no toca ninguna tabla de KM0.

CREATE DATABASE IF NOT EXISTS `animalista_db`
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `animalista_db`.`NOTICIAS` (
  `ID_Noticia` VARCHAR(24) PRIMARY KEY
    COMMENT 'va- + 16 hex del SHA-256 de la URL principal',
  `Tipo` VARCHAR(12) NOT NULL COMMENT 'NOTICIA, EVENTO, INICIATIVA o CAMPANA',
  `Titulo` VARCHAR(255) NOT NULL,
  `Resumen` VARCHAR(1200) NOT NULL COMMENT 'Resumen generado, nunca el artículo',
  `Fecha_Publicacion` DATE NOT NULL,
  `Fecha_Vigencia` DATE NOT NULL
    COMMENT 'Publicación + 10 días, o el fin del evento si es posterior. Pasada esta fecha se borra',
  `Imagen_URL` VARCHAR(2048) NULL COMMENT 'Foto de la fuente. NULL si la imagen es generada o no hay',
  `Imagen_Origen` VARCHAR(10) NULL COMMENT 'fuente | ia',
  `Municipio_INE` CHAR(5) NULL COMMENT 'Municipio principal, si consta',
  `Provincia` VARCHAR(60) NULL,
  `Datos` JSON NOT NULL COMMENT 'Ficha completa tal como la sirve la API',
  `Fecha_Creacion` TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `Fecha_Actualizacion` TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  INDEX `IDX_NOTICIAS_FECHA` (`Fecha_Publicacion`),
  INDEX `IDX_NOTICIAS_VIGENCIA` (`Fecha_Vigencia`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Imágenes generadas con IA para las noticias que no traen foto. Se guardan en
-- la base de datos porque el disco de Railway es efímero.
CREATE TABLE IF NOT EXISTS `animalista_db`.`NOTICIA_IMAGENES` (
  `ID_Noticia` VARCHAR(24) PRIMARY KEY,
  `Mime` VARCHAR(40) NOT NULL DEFAULT 'image/jpeg',
  `Bytes` MEDIUMBLOB NOT NULL,
  `Fecha_Creacion` TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT `FK_NOTICIA_IMAGEN` FOREIGN KEY (`ID_Noticia`)
    REFERENCES `animalista_db`.`NOTICIAS`(`ID_Noticia`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
